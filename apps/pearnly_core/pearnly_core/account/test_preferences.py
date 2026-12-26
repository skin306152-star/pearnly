"""Offline failure-boundary tests; no Site writes or outbound calls."""
import contextlib
import unittest
from unittest.mock import MagicMock, patch

from pearnly_core.account import oidc_session, preferences, profile


class TestPreferences(unittest.TestCase):
    def setUp(self):
        self.native = MagicMock()
        self.native.flags.pearnly_locale_synced = False
        self.native.session.user = "preview@example.test"
        self.native.session.sid = "session-a"
        self.native.AuthenticationError = PermissionError
        self.native.PermissionError = PermissionError
        self.native.throw.side_effect = lambda message, *args: (_ for _ in ()).throw(PermissionError(message))
        self.native.conf.pearnly_oidc_issuer = "https://identity.invalid/realms/test"
        self.native.conf.pearnly_oidc_client_id = "test"
        self.native.conf.pearnly_oidc_client_secret = "test-only"
        self.native.cache.get_value.return_value = {
            "id_token": "verified-id", "refresh_token": "old-refresh", "subject": "subject-a",
        }
        # 登录会话（refresh token）在不淘汰的状态存储（pearnly_core.execution.state）；与 frappe.cache 同一个替身
        p = patch("pearnly_core.execution.state.store", return_value=self.native.cache)
        p.start()
        self.addCleanup(p.stop)
        for module in (preferences, oidc_session, profile):
            p = patch.object(module, "frappe", self.native)
            p.start()
            self.addCleanup(p.stop)
            p = patch.object(module, "_", lambda text: text)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(oidc_session, "oidc_http")
        self.http = p.start()
        self.addCleanup(p.stop)
        p = patch.object(oidc_session, "remember")
        self.remember = p.start()
        self.addCleanup(p.stop)
        self.http.post.return_value = self.response(200, {"access_token": "user-bearer", "refresh_token": "rotated"})

    @staticmethod
    def response(status, body):
        response = MagicMock(status_code=status)
        response.json.return_value = body
        return response

    def test_guest_cannot_write_language(self):
        self.native.session.user = "Guest"
        with self.assertRaises(PermissionError):
            preferences.set_language("th")
        self.http.post.assert_not_called()
        self.native.get_doc.assert_not_called()

    def test_unknown_language_cannot_write(self):
        with self.assertRaises(PermissionError):
            preferences.set_language("invalid")
        self.http.post.assert_not_called()
        self.native.get_doc.assert_not_called()

    def test_expired_refresh_saves_choice_for_next_verified_login(self):
        self.http.post.return_value = self.response(401, {})
        self.assertEqual(preferences.set_language("th"), {"language": "th"})
        self.native.defaults.set_user_default.assert_called_with("pearnly_pending_locale", "th")
        self.assertEqual(self.native.get_doc.return_value.language, "th")

    def test_profile_for_another_subject_is_rejected(self):
        self.http.get.return_value = self.response(200, {"id": "subject-b"})
        with self.assertRaises(PermissionError):
            preferences.set_language("th")
        self.assertEqual(self.http.post.call_count, 1)  # refresh only
        self.native.get_doc.assert_not_called()
        self.remember.assert_called_once()  # rotation is preserved on failure

    def test_failed_readback_does_not_claim_local_success(self):
        self.http.get.side_effect = [
            self.response(200, {"id": "subject-a", "attributes": {"locale": ["en"]}}),
            self.response(200, {"attributes": {"locale": ["en"]}}),
        ]
        with self.assertRaises(PermissionError):
            preferences.set_language("th")
        self.native.get_doc.assert_not_called()

    def test_language_preserves_profile_and_updates_native_user(self):
        self.http.get.side_effect = [
            self.response(200, {"id": "subject-a", "firstName": "Preview", "attributes": {"other": ["keep"]}}),
            self.response(200, {"attributes": {"locale": ["zh-CN"]}}),
        ]
        self.assertEqual(preferences.set_language("zh"), {"language": "zh"})
        payload = self.http.post.call_args.kwargs["json"]
        self.assertEqual(payload, {"firstName": "Preview", "attributes": {"other": ["keep"], "locale": ["zh-CN"]}})
        self.native.get_doc.assert_called_once_with("User", "preview@example.test")
        self.assertEqual(self.native.get_doc.return_value.language, "zh")

    def profile(self):
        doc = MagicMock()
        doc.name = "preview@example.test"
        doc.language = "th"
        doc.is_new.return_value = False
        doc.has_value_changed.return_value = True
        doc.flags.pearnly_profile_locale_synced = False
        return doc

    def test_native_profile_syncs_identity_and_cookie(self):
        with patch.object(oidc_session, "update_locale") as update:
            preferences.sync_profile_language(self.profile())
            update.assert_called_once_with("th")
        # 自己在这台设备上改的：记住（对话页按它）
        self.native.local.cookie_manager.set_cookie.assert_called_with(
            "pearnly_locale", "th", max_age=preferences.DEVICE_DAYS * 86400, httponly=True)

    def test_native_profile_failure_aborts_save(self):
        with patch.object(oidc_session, "update_locale", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                preferences.sync_profile_language(self.profile())
        self.native.local.cookie_manager.set_cookie.assert_not_called()

    def test_profile_does_not_change_another_identity(self):
        doc = self.profile()
        doc.name = "another@example.test"
        with patch.object(oidc_session, "update_locale") as update:
            preferences.sync_profile_language(doc)
            update.assert_not_called()

    def test_verified_login_does_not_repeat_identity_write(self):
        doc = self.native.get_doc.return_value
        doc.language = "en"
        doc.save.side_effect = lambda **kw: self.assertTrue(self.native.flags.pearnly_locale_synced)
        preferences.apply_login_locale("preview@example.test", "th")
        self.assertFalse(self.native.flags.pearnly_locale_synced)

    def test_cloud_profile_cannot_set_a_local_password(self):
        doc = self.profile()
        doc.get.return_value = "fixture-not-a-real-password"
        with self.assertRaises(PermissionError):
            profile.reject_local_password(doc)

    def test_profile_without_password_remains_editable(self):
        doc = self.profile()
        doc.get.return_value = None
        profile.reject_local_password(doc)
        self.native.throw.assert_not_called()

    def test_credentials_are_scoped_to_current_session(self):
        oidc_session.forget()
        self.native.cache.delete_value.assert_called_once_with("pearnly_oidc_session:session-a")
        self.native.session.sid = "session-b"
        self.native.session.get.return_value = {}   # 会话里没有提示时才查状态存储
        oidc_session.logout_hint()
        self.native.cache.get_value.assert_called_with("pearnly_oidc_session:session-b")

    def sign_in(self, device, shown, picked=False, claim="zh-CN"):
        self.native.request.cookies = {"pearnly_locale": device} if device else {}
        self.native.local.cookie_manager.reset_mock()
        with patch.object(preferences, "_keep_for_write_back") as sync, \
                patch.object(preferences.user_defaults, "current", self.native.defaults.get_user_default), \
                patch.object(preferences, "apply_login_locale") as apply:
            preferences.finish_login_locale("preview@example.test", claim, shown, picked)
        return sync, apply

    def test_language_picked_before_login_beats_the_saved_one(self):
        # 2026-10-12：入口页选了英文，账号里存的是中文、身份服务给的也是中文 → 以这次选的为准，并写回身份服务
        self.native.defaults.get_user_default.return_value = "th"
        sync, apply = self.sign_in("zh-CN", "en", picked=True)
        self.assertEqual(sync.call_args.args[:2], ("preview@example.test", "en"))
        apply.assert_called_once_with("preview@example.test", "en")
        self.native.local.cookie_manager.set_cookie.assert_called_with(
            "pearnly_locale", "en", max_age=preferences.DEVICE_DAYS * 86400, httponly=True)
        sync, apply = self.sign_in("", "fr", picked=True)  # 不认识的不算，按之前没同步的
        self.assertEqual(sync.call_args.args[:2], ("preview@example.test", "th"))
        apply.assert_called_once_with("preview@example.test", "th")

    def test_first_sign_in_on_a_device_takes_the_language_the_login_page_showed(self):
        # 2026-10-13：泰文系统的新电脑，登录页按系统语言显示泰文（没点），账号是中文 → 泰文，写回身份服务、记在这台设备上
        self.native.defaults.get_user_default.return_value = None
        sync, apply = self.sign_in("", "th")
        self.assertEqual(sync.call_args.args[:2], ("preview@example.test", "th"))
        apply.assert_called_once_with("preview@example.test", "th")
        self.native.local.cookie_manager.set_cookie.assert_called_once_with(
            "pearnly_locale", "th", max_age=preferences.DEVICE_DAYS * 86400, httponly=True)

    def test_a_device_that_remembers_keeps_its_language(self):
        # 这台设备记住中文：登录页这次按系统显示泰文也不改；账号照身份服务给的，设备的续期
        self.native.defaults.get_user_default.return_value = None
        sync, apply = self.sign_in("zh-CN", "th", claim="th")
        sync.assert_not_called()
        apply.assert_called_once_with("preview@example.test", "th")
        self.native.local.cookie_manager.set_cookie.assert_called_once_with(
            "pearnly_locale", "zh-CN", max_age=preferences.DEVICE_DAYS * 86400, httponly=True)
        # 从后台登录（没有登录页语言）、设备也没记住：只按账号，不替设备定语言
        sync, apply = self.sign_in("", None, claim="zh-CN")
        apply.assert_called_once_with("preview@example.test", "zh-CN")
        self.native.local.cookie_manager.set_cookie.assert_not_called()

    def after_sign_in(self, claim, pending=None, answer=True, changed_meanwhile=None):
        """登录定下 th：返回（响应前请求了几次、待同步值先后、日志）。`answer` 是写回的结果或异常。"""
        kept, later = {"value": pending}, []
        self.native.local.request.after_response.add = later.append
        self.native.defaults.set_user_default.side_effect = lambda key, value, user: kept.__setitem__("value", value)

        def write(locale, chosen_at=None):
            self.assertEqual(locale, "th")
            if changed_meanwhile:
                kept["value"] = changed_meanwhile
            if isinstance(answer, Exception):
                raise answer
            return answer

        with patch.object(preferences.user_defaults, "current", lambda key, user: kept["value"]), \
                patch.object(preferences.after_response, "frappe", self.native), \
                patch.object(preferences, "one_at_a_time", lambda user: contextlib.nullcontext()), \
                patch.object(oidc_session, "update_locale", side_effect=write) as update, patch("builtins.print"):
            preferences._keep_for_write_back("preview@example.test", "th", claim)
            before = (update.call_count, kept["value"])
            for job in later:
                job()
        return before, update.call_count, kept["value"]

    def test_the_same_language_is_not_written_and_clears_an_old_pending_one(self):
        self.assertEqual(self.after_sign_in("th", pending="en"), ((0, None), 0, None))

    def test_another_language_is_written_after_the_response(self):
        self.assertEqual(self.after_sign_in("en"), ((0, "th"), 1, None))
        self.native.db.commit.assert_called()  # 响应之后框架不再提交，要自己提交

    def test_a_failed_write_back_is_logged_and_kept_for_the_next_sign_in(self):
        for answer in (False, ConnectionError("down")):
            self.native.logger.return_value.warning.reset_mock()
            self.assertEqual(self.after_sign_in("en", answer=answer), ((0, "th"), 1, "th"))
            self.native.logger.return_value.warning.assert_called_once()

    def test_a_choice_made_meanwhile_is_not_cleared(self):
        self.assertEqual(self.after_sign_in("en", changed_meanwhile="ja"), ((0, "th"), 1, "ja"))

    def test_profile_changes_of_one_person_wait_for_each_other(self):
        lock, steps = self.native.cache.lock.return_value, []
        lock.acquire.side_effect = lambda: steps.append("lock") or True
        lock.release.side_effect = lambda: steps.append("release")
        self.native.db.commit.side_effect = lambda: steps.append("commit")
        with preferences.one_at_a_time("a@example.test"):
            steps.append("work")
        self.assertEqual(steps, ["lock", "commit", "work", "commit", "release"])
        steps.clear()
        with self.assertRaises(KeyError), preferences.one_at_a_time("a@example.test"):
            raise KeyError
        self.assertEqual(steps, ["lock", "commit", "release"])  # 出错不提交，照样放手

    def test_signing_out_meanwhile_does_not_bring_the_credentials_back(self):
        saved = self.native.cache.get_value.return_value
        self.native.cache.get_value.side_effect = [saved, None]  # 等刷新令牌的工夫退出了
        self.assertFalse(oidc_session.update_locale("th", chosen_at=100))
        self.remember.assert_not_called()
        self.http.get.assert_not_called()
        self.native.cache.get_value.side_effect = [saved, saved, None]  # 写语言的工夫退出了
        self.http.get.side_effect = [self.response(200, {"id": "subject-a"}),
                                     self.response(200, {"attributes": {"locale": ["th"]}})]
        self.assertTrue(oidc_session.update_locale("th", chosen_at=100))
        self.remember.assert_called_once()  # 只有写之前那次

    def test_an_older_choice_never_overwrites_a_newer_one_of_the_same_session(self):
        self.native.cache.get_value.return_value = {
            "id_token": "verified-id", "refresh_token": "old-refresh", "subject": "subject-a", "locale_at": 200}
        self.assertTrue(oidc_session.update_locale("th", chosen_at=100))
        self.http.post.assert_not_called()
        self.assertEqual(self.native.cache.get_value.call_args.kwargs, {"use_local_cache": False})

    def test_page_requests_use_the_page_language(self):
        # 日语 11-08 起是界面语言（9810fed69）；不认识的语言照旧不动
        for header, want in (("th", "th"), ("en", "en"), ("ja", "ja"), ("ko", "en"), ("zh-CN", "en"), (None, "en")):
            self.native.local.lang = "en"
            self.native.request.headers = {"X-Pearnly-Lang": header} if header else {}
            preferences.use_page_language()
            self.assertEqual(self.native.local.lang, want, header)

    def test_unsupported_login_locale_does_not_overwrite_preference(self):
        preferences.apply_login_locale("preview@example.test", "unknown")
        self.native.get_doc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
