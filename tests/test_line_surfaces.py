"""站外 LINE 表面随部署同步（pearnly_core.line_surfaces + 三个产品的富菜单模块）。

11-26 事故：ris 的 DMS 富菜单 9 月开户后从没随部署更新。部署的 surfaces 步骤逐站对照、有漂移才发布、发布后回读，
回读仍不一致就失败；没有渠道凭据的站点跳过并列出。

Run with Frappe installed (candidate image). No Site, database, LINE, Redis or network:
LINE, the lock store, the hooks and the site config are stand-ins.
"""
import contextlib
import importlib
import json
import unittest
from unittest.mock import MagicMock, patch

import frappe

from pearnly_core import line_surfaces
from pearnly_core.line_surfaces import __main__ as runner

# 产品 → hooks 声明的表面模块；ERP / Cowork 的发布仍在原菜单模块（PUBLISHER），表面模块只读对照与回退
MODULES = {"erp": "pearnly_erp_portal.integrations.line_menu_surface", "cowork": "pearnly_cowork.line.menu_surface",
           "dms": "pearnly_dms.menu.rich_menu"}
PUBLISHER = {"erp": "pearnly_erp_portal.integrations.line_menu", "cowork": "pearnly_cowork.line.menu",
             "dms": "pearnly_dms.menu.rich_menu"}


class Channel:
    """一个 Messaging API 频道的替身：菜单列表、默认菜单、图。``accept=False`` 时建菜单不落到列表里（发布没生效）。"""

    def __init__(self, accept=True):
        self.menus, self.images, self.default, self.accept, self.created = [], set(), "", accept, 0
        self.bodies, self.pictures, self.user_menus = {}, {}, {}

    def request(self, method, url, *, session=None, **kwargs):
        path = url.split("/v2/bot/", 1)[1]
        if path == "richmenu/list":
            return Response({"richmenus": list(self.menus)})
        if path == "info":
            return Response({"userId": getattr(self, "bot", "Ubot-channel-1")})
        if method == "POST" and path == "richmenu":
            self.created += 1
            menu_id = f"richmenu-new-{self.created}"
            if self.accept:
                self.menus.append({"richMenuId": menu_id, "name": kwargs["json"]["name"]})
                self.bodies[menu_id] = dict(kwargs["json"])
            return Response({"richMenuId": menu_id})
        if path.endswith("/content"):
            menu_id = path.split("/")[1]
            if method == "POST":
                self.images.add(menu_id)
                self.pictures[menu_id] = kwargs.get("data")
                return Response({})
            return Response({}, status=200 if menu_id in self.images else 404, content=self.pictures.get(menu_id))
        if method == "GET" and path.startswith("richmenu/") and path.count("/") == 1:
            menu_id = path.split("/")[1]
            return Response(self.bodies.get(menu_id, {}), status=200 if menu_id in self.bodies else 404)
        if path.startswith("user/U") and path.split("/")[1] in getattr(self, "rejected", ()):
            response = Response({}, status=400)
            response.text = "{\"message\":\"The value for the 'userId' parameter is invalid\"}"
            return response
        if path.startswith("user/U") and path.endswith("/richmenu") and method == "GET":
            menu_id = self.user_menus.get(path.split("/")[1])
            return Response({"richMenuId": menu_id} if menu_id else {}, status=200 if menu_id else 404)
        if path == "user/all/richmenu":
            return Response({"richMenuId": self.default} if self.default else {}, status=200 if self.default else 404)
        if method == "POST" and path.startswith("user/all/richmenu/"):
            self.default = path.rsplit("/", 1)[1]
        return Response({})

    def seed(self, module, names: dict):
        """把 ``names``（键 → 菜单名）作为已发布的菜单放上频道（body 与图取 ``module.release``），返回对应的站点配置。"""
        config = {}
        for index, (k, name) in enumerate(sorted(names.items())):
            menu_id = f"richmenu-old-{index}"
            self.menus.append({"richMenuId": menu_id, "name": name})
            self.images.add(menu_id)
            self.bodies[menu_id], self.pictures[menu_id] = module.release(k)
            config[k] = menu_id
        if module.__name__.endswith("rich_menu"):
            config["basic"], config["query"] = config["th:basic"], config["th:query"]
            self.default = config["basic"]
        return config


class Response:
    def __init__(self, body, status=200, content=None):
        self.status_code, self._body, self.text = status, body, ""
        self.content = content if content is not None else (b"{}" if body else b"")

    def close(self):
        pass

    def json(self):
        return self._body


class Store:
    def make_key(self, key):
        return key

    def lock(self, key, *, timeout, blocking_timeout):
        return Lock()


class Lock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Surfaces(unittest.TestCase):
    def setUp(self):
        self.conf = {"pearnly_line_liff_id": "1234-abcd"}
        self.reconciled = []
        # 有效绑定的人 → 他该挂哪个键（替身的 remount 照这个挂当前配置里的编号）；remount_works=False 模拟重挂没生效
        self.bindings, self.remount_works = {}, True

    def stage(self, product, channel, *, can_send=True, version="v2", image_version=None):
        image_version = image_version or version
        surface = importlib.import_module(MODULES[product])
        module = importlib.import_module(PUBLISHER[product])
        store = Store()
        conf = self.conf

        def update_site_config(key, value, *a, **k):
            conf[key] = value

        stack = [
            patch.object(module.line, "can_send", lambda: can_send),
            patch.object(module.line, "request", channel.request),
            patch.object(module, "reconcile", lambda: self.reconciled.append(product)),
            patch("frappe.installer.update_site_config", update_site_config),
            patch.object(frappe, "conf", conf, create=True),
            patch.object(frappe, "db", MagicMock(), create=True),
            patch.object(frappe.local, "site", f"test{product}.test", create=True),
            patch.object(frappe, "get_hooks", lambda name: [{"product": p, "module": m} for p, m in MODULES.items()]
                         if name == line_surfaces.HOOK else []),
            # 内容与图不是这里要测的：换成按参数（和「代码版本」）区分的小替身
            patch.object(module, "payload", lambda *args: {"chatBarText": "menu " + version, "areas": [
                {"bounds": {"x": 0, "y": 0, "width": 833, "height": 843},
                 "action": {"type": "postback", "label": f"{args!r} {version}", "data": "a=1"}}]}),
            patch.object(module, "_image", lambda *args: (repr(args) + image_version).encode()),
        ]
        stack.append(patch.object(module, "_state_store", lambda: store) if hasattr(module, "_state_store")
                     else patch.object(module.pearnly_state, "store", lambda: store))
        if hasattr(surface, "_IMAGES"):
            stack.append(patch.dict(surface._IMAGES, {}, clear=True))
        if surface is not module:
            stack.append(patch.object(surface.line, "can_send", lambda: can_send))

        def remount(line_user_id):
            if line_user_id in getattr(channel, "rejected", ()):
                raise RuntimeError("LINE rich menu HTTP 400: The value for the 'userId' parameter is invalid")
            key = self.bindings[line_user_id]
            if not self.remount_works:
                return
            if key:
                channel.user_menus[line_user_id] = conf[surface.CONFIG][key]
            else:
                channel.user_menus.pop(line_user_id, None)

        stack += [patch.object(surface, "remount", remount),
                  patch.object(surface, "wants_menu", lambda line_user_id: bool(self.bindings.get(line_user_id))),
                  patch.object(frappe, "get_all", lambda doctype, filters=None, pluck=None, **k: list(self.bindings)
                               if doctype == "Pearnly LINE Binding" and filters == {"status": "active"} else [])]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)
        return surface

    def published_old(self, product, channel, image_version="v1"):
        """频道上挂着上一版（v1）的菜单，站点配置指着它们。"""
        old = self.stage(product, channel, version="v1", image_version=image_version)
        config = channel.seed(old, old.wanted())
        patch.stopall()
        self.conf[old.CONFIG] = config

    def test_no_drift_means_no_publish(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                module = self.stage(product, channel)
                self.conf[module.CONFIG] = channel.seed(module, module.wanted())
                rows = line_surfaces.sync_site(product, emit=lambda text: self.fail("no BEFORE without drift"))
                self.assertEqual(rows["rich_menu"]["published"], False)
                self.assertTrue(rows["rich_menu"]["ok"])
                self.assertEqual(channel.created, 0)
                patch.stopall()

    def test_drift_publishes_logs_before_and_reads_back(self):
        for product in MODULES:
            with self.subTest(product):
                channel, lines = Channel(), []
                self.published_old(product, channel)
                module = self.stage(product, channel)
                before = dict(self.conf[module.CONFIG])
                self.assertFalse(line_surfaces.clean(module.drift()))
                rows = line_surfaces.sync_site(product, emit=lines.append)
                row = rows["rich_menu"]
                self.assertTrue(row["published"] and row["ok"])
                self.assertTrue(row["was"]["behind"])
                self.assertEqual(json.loads(lines[1].removeprefix("BEFORE "))["config"], before)
                self.assertTrue(line_surfaces.clean(module.drift()))
                self.assertIn(product, self.reconciled)
                if product == "dms":
                    self.assertEqual(channel.default, self.conf[module.CONFIG]["th:basic"])
                patch.stopall()
                self.reconciled.clear()

    def test_plan_says_which_text_changed_and_whether_the_image_did(self):
        """部署前与部署日志的 PLAN：文字字段逐项列出旧 → 新，图逐字节比（11-28 Cowork 12 套：只改了文字、图不变）。"""
        for product in MODULES:
            with self.subTest(product):
                channel, lines = Channel(), []
                self.published_old(product, channel, image_version="same")
                module = self.stage(product, channel, image_version="same")
                changes = line_surfaces.check_site(product)["rich_menu"]["changes"]
                self.assertEqual(set(changes), set(module.drift()["behind"]))
                one = changes[sorted(changes)[0]]
                self.assertEqual(one["image"], "same")
                self.assertIn("chatBarText: menu v1 -> menu v2", one["text"])
                self.assertTrue(any(t.startswith("cell 1 label: ") and t.endswith(" v2") for t in one["text"]), one["text"])
                line_surfaces.sync_site(product, emit=lines.append)
                plan = json.loads(lines[0].removeprefix("PLAN "))
                self.assertTrue(lines[0].startswith("PLAN ") and lines[1].startswith("BEFORE "))
                self.assertEqual(plan["changes"], changes)
                patch.stopall()
                channel, lines = Channel(), []
                self.published_old(product, channel)
                self.stage(product, channel)
                changes = line_surfaces.check_site(product)["rich_menu"]["changes"]
                self.assertEqual({row["image"] for row in changes.values()}, {"changed"})
                patch.stopall()

    def test_bound_users_are_remounted_and_read_back(self):
        """发布后当场重挂：挂着个人菜单的人数与发布前一致、每个人都挂到这一版；没生效就失败（部署失败）。"""
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                keys = sorted(k for k in self.conf[module.CONFIG] if ":" in k)
                old = dict(self.conf[module.CONFIG])
                # carol 没权限、本来就没挂；dave 以前漏挂，这次补上
                self.bindings = {"Ualice": keys[0], "Ubob": keys[-1], "Ucarol": None, "Udave": keys[0]}
                channel.user_menus = {"Ualice": old[keys[0]], "Ubob": old[keys[-1]]}
                self.remount_works = True
                row = line_surfaces.sync_site(product, emit=lambda text: None)["rich_menu"]
                self.assertEqual((row["mounted_before"], row["mounted_after"]), (2, 3))
                new = self.conf[module.CONFIG]
                self.assertEqual(channel.user_menus, {"Ualice": new[keys[0]], "Ubob": new[keys[-1]], "Udave": new[keys[0]]})
                self.assertNotEqual(new[keys[0]], old[keys[0]])
                patch.stopall()
                # 发布前挂着、按规则已不该有（权限收回后旧菜单没摘）：摘掉是对的，只计数
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                self.bindings = {"Ualice": None}
                channel.user_menus = {"Ualice": dict(self.conf[module.CONFIG])[keys[0]]}
                row = line_surfaces.sync_site(product, emit=lambda text: None)["rich_menu"]
                self.assertEqual((row["mounted_after"], row["removed_by_rules"]), (0, 1))
                patch.stopall()
                # 该有却没挂上（重挂没生效、被摘了）→ 失败
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                self.bindings = {"Ualice": keys[0]}
                channel.user_menus = {"Ualice": dict(self.conf[module.CONFIG])[keys[0]]}
                with patch.object(module, "remount", lambda uid: channel.user_menus.pop(uid, None)):
                    with self.assertRaisesRegex(RuntimeError, "lost: \\['Ualice'\\]"):
                        line_surfaces.sync_site(product, emit=lambda text: None)
                patch.stopall()

    def test_user_ids_line_rejects_are_skipped_not_a_failure(self):
        """部署回读留下的假身份：LINE 回 400 userId。跳过并计数，不让整站（整次部署）失败；别的错照样失败。"""
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                key = sorted(k for k in self.conf[module.CONFIG] if ":" in k)[0]
                self.bindings = {"Ualice": key, "Ufake": key}
                channel.user_menus = {"Ualice": self.conf[module.CONFIG][key]}
                channel.rejected = {"Ufake"}
                row = line_surfaces.sync_site(product, emit=lambda text: None)["rich_menu"]
                self.assertEqual((row["mounted_before"], row["mounted_after"], row["rejected_ids"]), (1, 1, 1))
                patch.stopall()

    def test_remount_that_leaves_users_on_old_menus_fails(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                key = sorted(k for k in self.conf[module.CONFIG] if ":" in k)[0]
                self.bindings = {"Ualice": key}
                channel.user_menus = {"Ualice": self.conf[module.CONFIG][key]}
                self.remount_works = False
                with self.assertRaisesRegex(RuntimeError, "remount readback: 1 users had a personal menu before, 1 after; "
                                                          "lost: \\[\\]; not on this release: \\['Ualice'\\]"):
                    line_surfaces.sync_site(product, emit=lambda text: None)
                patch.stopall()

    def test_never_published_is_left_to_onboarding(self):
        """开户没发布过的站点部署不抢先发（DMS 会换官方号默认菜单）；缺几个键（加了语言 / 组合）照常发。"""
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                module = self.stage(product, channel)
                self.conf.pop(module.CONFIG, None)
                self.assertEqual(len(module.drift()["missing"]), len(module.wanted()))
                rows = line_surfaces.sync_site(product, emit=lambda text: None)
                self.assertEqual(rows, {"rich_menu": {"skip": line_surfaces.NEVER_PUBLISHED}})
                self.assertEqual(channel.created, 0)
                config = channel.seed(module, module.wanted())
                config.pop(sorted(k for k in config if ":" in k)[0])
                self.conf[module.CONFIG] = config
                self.assertTrue(line_surfaces.sync_site(product, emit=lambda text: None)["rich_menu"]["published"])
                patch.stopall()

    def test_publish_that_does_not_land_fails_the_deploy(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                channel.accept = False
                self.stage(product, channel)
                with self.assertRaisesRegex(RuntimeError, "still differs after publish"):
                    line_surfaces.sync_site(product, emit=lambda text: None)
                patch.stopall()

    def test_sites_without_credentials_are_skipped_with_a_reason(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.stage(product, channel, can_send=False)
                rows = line_surfaces.sync_site(product, emit=lambda text: None)
                self.assertEqual(rows, {"rich_menu": {"skip": "no LINE channel credentials"}})
                self.assertEqual(channel.created, 0)
                patch.stopall()

    def test_dms_without_liff_is_skipped(self):
        self.conf.pop("pearnly_line_liff_id")
        self.stage("dms", Channel())
        self.assertEqual(line_surfaces.check_site("dms"), {"rich_menu": {"skip": "no LIFF"}})

    def test_dms_default_menu_is_part_of_the_drift(self):
        channel = Channel()
        module = self.stage("dms", channel)
        self.conf[module.CONFIG] = channel.seed(module, module.wanted())
        channel.default = "richmenu-someone-else"
        self.assertIs(module.drift()["default"], False)
        line_surfaces.sync_site("dms", emit=lambda text: None)
        self.assertIs(module.drift()["default"], True)

    def test_only_the_sites_own_product_is_used(self):
        self.stage("cowork", Channel())
        modules = line_surfaces.declared("cowork")
        self.assertEqual([m.__name__ for m in modules], [MODULES["cowork"]])

    def test_restore_puts_back_the_before_config(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                before = dict(self.conf[module.CONFIG])
                line_surfaces.sync_site(product, emit=lambda text: None)
                self.assertNotEqual(self.conf[module.CONFIG], before)
                line_surfaces.restore_site(product, "rich_menu", before)
                self.assertEqual(self.conf[module.CONFIG], before)
                if product == "dms":
                    self.assertEqual(channel.default, before["basic"])
                patch.stopall()

    # ── 12-02 事故：LINE 偶发 5xx / 读超时。共用层 rich_menu 有限次重试，报错带方法、路径、第几套、LINE 请求号 ──

    def flaky(self, channel, fail):
        """``fail(method, path, n)`` 返回要替换的响应（或要抛的异常）；``n`` 是这一类调用第几次。返回 None 走频道本身。"""
        seen, real = {}, channel.request

        def request(method, url, **kwargs):
            path = url.split("/v2/bot/", 1)[1]
            kind = (method, "content" if path.endswith("/content") else path if path == "richmenu/list" else path.split("/")[0])
            seen[kind] = seen.get(kind, 0) + 1
            outcome = fail(method, path, seen[kind])
            if outcome is not None:
                self.injected.append((method, path))
            if isinstance(outcome, Exception):
                raise outcome
            if outcome == "apply-then-500":
                real(method, url, **kwargs)
                outcome = Response({}, status=500)
            return outcome or real(method, url, **kwargs)

        channel.request, self.seen = request, seen
        self.slept, self.injected = [], []
        sleeper = patch("pearnly_core.line_surfaces.rich_menu.time.sleep", self.slept.append)
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_line_5xx_and_read_timeouts_are_retried_and_the_publish_lands(self):
        import requests

        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                busy = Response({}, status=500)
                busy.text = '{"message":"Internal Server Error"}'
                # 建第 3 套时 LINE 回两次 500，传第 5 张图读超时一次，列表回一次 429
                self.flaky(channel, lambda method, path, n: busy if (method, path, n) in {("POST", "richmenu", 3), ("POST", "richmenu", 4)}
                           else requests.ReadTimeout("read timed out") if path.endswith("/content") and method == "POST" and n == 5
                           else Response({}, status=429) if path == "richmenu/list" and n == 2 else None)
                module = self.stage(product, channel)
                row = line_surfaces.sync_site(product, emit=lambda text: None)["rich_menu"]
                self.assertTrue(row["published"] and row["ok"])
                # 每次出错都等一下再试；三类故障（建菜单 500 两次、传图读超时、列表 429）都碰到了
                self.assertEqual(len(self.slept), len(self.injected), self.injected)
                self.assertEqual({m for m, _ in self.injected} >= {"POST", "GET"}, True, self.injected)
                self.assertEqual(sum(1 for m, p in self.injected if (m, p) == ("POST", "richmenu")), 2, self.injected)
                self.assertTrue(line_surfaces.clean(module.drift()))
                patch.stopall()

    def test_retries_run_out_with_method_path_set_number_and_line_request_id(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                busy = Response({}, status=500)
                busy.text, busy.headers = '{"message":"Internal Server Error"}', {"x-line-request-id": "req-abc"}
                self.flaky(channel, lambda method, path, n: busy if method == "POST" and path.endswith("/content") and n >= 2 else None)
                self.stage(product, channel)
                with self.assertRaisesRegex(RuntimeError, r"rich menu 2/\d+ \S+: LINE rich menu POST richmenu/richmenu-new-2/content "
                                                          r"HTTP 500 request req-abc: .*Internal Server Error"):
                    line_surfaces.sync_site(product, emit=lambda text: None)
                self.assertEqual(self.slept, [2, 5, 15])
                patch.stopall()

    def test_an_upload_that_landed_despite_a_5xx_counts_as_done(self):
        """LINE 回 5xx 但图其实传上了：重试得到 400「already been uploaded」，当作成功，不让发布失败。"""
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                real = channel.request

                def uploaded_twice(method, url, **kwargs):
                    menu_id = url.split("/v2/bot/", 1)[1].split("/")[1] if url.endswith("/content") else ""
                    if method == "POST" and menu_id in channel.images:
                        response = Response({}, status=400)
                        response.text = '{"message":"An image has already been uploaded to the richmenu"}'
                        return response
                    return real(method, url, **kwargs)

                channel.request = uploaded_twice
                self.flaky(channel, lambda method, path, n: "apply-then-500" if method == "POST" and path.endswith("/content") and n == 1
                           else None)
                self.stage(product, channel)
                self.assertTrue(line_surfaces.sync_site(product, emit=lambda text: None)["rich_menu"]["published"])
                patch.stopall()

    def test_client_errors_are_not_retried(self):
        channel = Channel()
        self.published_old("erp", channel)
        bad = Response({}, status=400)
        bad.text = '{"message":"Invalid request body"}'
        self.flaky(channel, lambda method, path, n: bad if (method, path) == ("POST", "richmenu") else None)
        self.stage("erp", channel)
        with self.assertRaisesRegex(RuntimeError, r"rich menu 1/\d+ .*POST richmenu HTTP 400: .*Invalid request body"):
            line_surfaces.sync_site("erp", emit=lambda text: None)
        self.assertEqual((self.slept, self.seen[("POST", "richmenu")]), ([], 1))

    def test_new_menus_upload_their_image_without_asking_first(self):
        """刚建的菜单必然没图：直接传，不再 GET 问（每站发布少约三分之一的请求）；已有的才问。"""
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                self.flaky(channel, lambda method, path, n: None)
                module = self.stage(product, channel)
                line_surfaces.sync_site(product, emit=lambda text: None)
                created = self.seen[("POST", "richmenu")]
                self.assertEqual(created, len(module.wanted()))
                self.assertEqual(self.seen[("POST", "content")], created)
                # 只剩 explain（PLAN 逐套比图）那几次 GET，发布本身没问
                self.assertEqual(self.seen.get(("GET", "content"), 0), len(module.wanted()))
                patch.stopall()

    # ── 旧套清理（prune）：保留集合按频道汇总、只删本产品前缀；发布把上一版存进 PREVIOUS ──

    def test_publish_keeps_the_previous_release_for_rollback_and_prune(self):
        for product in MODULES:
            with self.subTest(product):
                channel = Channel()
                self.published_old(product, channel)
                module = self.stage(product, channel)
                before = dict(self.conf[module.CONFIG])
                line_surfaces.sync_site(product, emit=lambda text: None)
                self.assertEqual(self.conf[module.PREVIOUS], before)
                after = dict(self.conf[module.CONFIG])
                importlib.import_module(PUBLISHER[product]).publish()  # 同一版再发一次：上一版不被自己覆盖
                self.assertEqual((self.conf[module.PREVIOUS], self.conf[module.CONFIG]), (before, after))
                patch.stopall()

    def test_prune_keeps_current_previous_default_and_mounted_menus_of_its_own_product_only(self):
        from pearnly_core.line_surfaces import prune

        for product in MODULES:
            with self.subTest(product):
                channel, self.bindings = Channel(), {}
                self.published_old(product, channel)
                module = self.stage(product, channel)
                line_surfaces.sync_site(product, emit=lambda text: None)
                stale = {"richMenuId": "richmenu-stale", "name": f"pearnly-{product}-th-x-000000000000"}
                mounted = {"richMenuId": "richmenu-mounted", "name": f"pearnly-{product}-th-y-111111111111"}
                default = {"richMenuId": "richmenu-default", "name": f"pearnly-{product}-default-222222222222"}
                others = [{"richMenuId": "richmenu-hand", "name": "made in LINE console"},
                          {"richMenuId": "richmenu-other", "name": "pearnly-zzz-th-x-333333333333"}]
                channel.menus += [stale, mounted, default, *others]
                if product != "dms":  # DMS 的默认菜单是它自己发布的那套
                    channel.default = "richmenu-default"
                self.bindings = {"Ualice": sorted(k for k in self.conf[module.CONFIG] if ":" in k)[0]}
                channel.user_menus = {"Ualice": "richmenu-mounted"}
                facts = prune.site_facts(product, module)
                self.assertEqual(facts["channel"], "Ubot-channel-1")
                result = prune.plan(product, {"a": facts})["Ubot-channel-1"]
                expected = ["richmenu-stale"] + ([] if product != "dms" else ["richmenu-default"])
                self.assertEqual([menu_id for menu_id, _ in result["deletable"]], sorted(expected))
                self.assertEqual(result["skip"], "")
                kept = set(self.conf[module.CONFIG].values()) | set(self.conf[module.PREVIOUS].values())
                self.assertTrue(kept <= set(facts["keep"]))
                patch.stopall()

    def test_prune_plans_per_channel_and_skips_everything_when_a_site_is_unreadable(self):
        from pearnly_core.line_surfaces import prune

        shared = {"m1": "pearnly-erp-a", "m2": "pearnly-erp-b", "m3": "pearnly-erp-c"}
        facts = {"testalpha": {"channel": "C1", "keep": {"m1"}, "menus": shared},
                 "testerp": {"channel": "C1", "keep": {"m2"}, "menus": shared},
                 "gize": {"channel": "C2", "keep": set(), "menus": {"m9": "pearnly-erp-z"}}}
        plans = prune.plan("erp", facts)
        self.assertEqual(plans["C1"]["sites"], ["testalpha", "testerp"])
        self.assertEqual(plans["C1"]["deletable"], [("m3", "pearnly-erp-c")], "a menu another site on the channel uses stays")
        self.assertEqual((plans["C2"]["total"], plans["C2"]["kept"]), (1, 0))
        facts["vision"] = {"error": "cannot connect"}
        self.assertTrue(all(row["skip"] for row in prune.plan("erp", facts).values()))


class FakeFrappe:
    """``runner`` 里 ``frappe`` 的替身：每站一份配置，``connect`` 可以按站失败。"""

    def __init__(self, sites):
        self.sites, self.conf, self.site, self.db = sites, None, None, MagicMock()

    def init(self, site, sites_path):
        self.site, self.conf = site, self.sites[site]

    def connect(self):
        if self.conf.get("__broken"):
            raise RuntimeError("cannot connect")

    def destroy(self):
        self.site = self.conf = None


class Runner(unittest.TestCase):
    """``python -m pearnly_core.line_surfaces``：逐站跑、出错的站点不挡后面的站、有漂移 / 出错退出码 1、跳过的照列。"""

    def run_main(self, sites, mode="check"):
        fake, lines, self.visited = FakeFrappe(sites), [], []

        def rows(product, **kwargs):
            self.visited.append(fake.site)
            if fake.conf.get("__raise"):
                raise RuntimeError(fake.conf["__raise"])
            return fake.conf["__rows"]

        with patch.object(runner, "frappe", fake), patch.object(runner.os, "listdir", lambda path: list(sites)), \
                patch.object(runner.os.path, "isfile", lambda path: True), \
                patch.object(runner.line_surfaces, "check_site", rows), patch.object(runner.line_surfaces, "sync_site", rows), \
                patch("builtins.print", lambda text, **k: lines.append(text)):
            code = runner.main([mode, "--product", "cowork"])
        self.lines = lines
        summary = [line for line in lines if line.startswith("SUMMARY ")]
        return code, json.loads(summary[0].removeprefix("SUMMARY "))

    def test_test_tenants_go_first_and_a_failed_sync_leaves_the_formal_tenants_alone(self):
        """11-28 主会话：testcowork 的发布是 erpcowork 之前的真实演练——测试站先，测试站不过就停，后面的正式站不动。"""
        ok = {"rich_menu": {"behind": [], "missing": [], "ok": True, "published": True}}
        sites = {"erpcowork.pearnly.com": {"pearnly_product": "cowork", "__rows": ok},
                 "acme.pearnly.com": {"pearnly_product": "cowork", "__rows": ok},
                 "testcowork.pearnly.com": {"pearnly_product": "cowork", "__raise": "remount readback: lost"}}
        code, summary = self.run_main(sites, mode="sync")
        self.assertEqual(code, 1)
        self.assertEqual(self.visited, ["testcowork.pearnly.com"])
        self.assertEqual(summary["not_run"], ["acme.pearnly.com", "erpcowork.pearnly.com"])
        self.assertTrue(any(line.startswith("ROLLBACK testcowork.pearnly.com: ") and "restore --product cowork" in line
                            for line in self.lines))
        sites["testcowork.pearnly.com"] = {"pearnly_product": "cowork", "__rows": ok}
        code, summary = self.run_main(sites, mode="sync")
        self.assertEqual((code, summary["not_run"]), (0, []))
        self.assertEqual(self.visited, ["testcowork.pearnly.com", "acme.pearnly.com", "erpcowork.pearnly.com"])

    def test_after_the_rehearsal_one_formal_site_failing_does_not_stop_the_others(self):
        """12-02：演示频道 erprec 一次 LINE 500 挡住了后面 5 家正式租户。测试站都过了之后逐站独立：失败记下、接着跑，最后退出码 1。"""
        ok = {"rich_menu": {"behind": [], "missing": [], "ok": True, "published": True}}
        sites = {"testerp.pearnly.com": {"pearnly_product": "cowork", "__rows": ok},
                 "erprec.pearnly.com": {"pearnly_product": "cowork", "__raise": "LINE rich menu POST richmenu HTTP 500"},
                 "gize.pearnly.com": {"pearnly_product": "cowork", "__rows": ok},
                 "vision.pearnly.com": {"pearnly_product": "cowork", "__broken": True},
                 "zeta.pearnly.com": {"pearnly_product": "cowork", "__rows": ok}}
        code, summary = self.run_main(sites, mode="sync")
        self.assertEqual(code, 1)
        self.assertEqual(self.visited, ["testerp.pearnly.com", "erprec.pearnly.com", "gize.pearnly.com", "zeta.pearnly.com"])
        self.assertEqual((sorted(summary["failed"]), summary["not_run"]), (["erprec.pearnly.com", "vision.pearnly.com"], []))
        self.assertEqual(summary["published"], ["testerp.pearnly.com rich_menu", "gize.pearnly.com rich_menu",
                                                "zeta.pearnly.com rich_menu"])

    def test_check_still_reads_every_site_after_a_failure(self):
        ok = {"rich_menu": {"behind": [], "missing": [], "ok": True}}
        code, summary = self.run_main({"testcowork.pearnly.com": {"pearnly_product": "cowork", "__raise": "x"},
                                       "erpcowork.pearnly.com": {"pearnly_product": "cowork", "__rows": ok}})
        self.assertEqual(self.visited, ["testcowork.pearnly.com", "erpcowork.pearnly.com"])
        self.assertEqual((list(summary["failed"]), summary["not_run"]), (["testcowork.pearnly.com"], []))

    def test_drift_skips_and_failures_are_reported(self):
        code, summary = self.run_main({
            "a.test": {"pearnly_product": "cowork", "__rows": {"rich_menu": {"behind": ["en:intake"], "missing": [], "ok": False}}},
            "b.test": {"pearnly_product": "cowork", "__rows": {"rich_menu": {"skip": "no LINE channel credentials"}}},
            "c.test": {"pearnly_product": "erp", "__rows": {"rich_menu": {"ok": False}}},
            "d.test": {"pearnly_product": "cowork", "__broken": True},
            "e.test": {"pearnly_product": "cowork", "__rows": {"rich_menu": {"behind": [], "missing": [], "ok": True}}},
            "f.test": {"pearnly_product": "cowork", "__rows": {}},
        })
        self.assertEqual(code, 1)
        self.assertEqual(summary["drift"], ["a.test rich_menu"])
        self.assertEqual(summary["skipped"], {"b.test rich_menu": "no LINE channel credentials"})
        self.assertEqual(list(summary["failed"]), ["d.test", "f.test"])
        self.assertEqual(summary["ok"], ["e.test rich_menu"])

    def prune_main(self, sites, facts, *argv, failing_delete=(), sync_fails=(), published=()):
        """跑 ``runner.main``：LINE 换成 ``facts``（每站一份 site_facts），删除记进 ``self.deleted``。"""
        from pearnly_core.line_surfaces import prune

        fake, lines = FakeFrappe(sites), []
        remaining = {site: len(row["menus"]) for site, row in facts.items()}
        module = MagicMock(CONFIG="pearnly_erp_line_menus", ready=lambda: "", drift=lambda: {"behind": [], "missing": []})
        ok = {"rich_menu": {"behind": [], "missing": [], "ok": True, "published": False}}

        def delete(ids):
            self.deleted.append((fake.site, ids))
            if fake.site in failing_delete:
                return {"deleted": 0, "failed": {ids[0]: "HTTP 500"}}
            remaining[fake.site] -= len(ids)
            return {"deleted": len(ids), "failed": {}}

        def sync_site(product, emit):
            if fake.site in sync_fails:
                raise RuntimeError("LINE rich menu POST richmenu HTTP 500")
            return {"rich_menu": {**ok["rich_menu"], "published": True}} if fake.site in published else ok

        with patch.object(runner, "frappe", fake), patch.object(runner.os, "listdir", lambda path: list(sites)), \
                patch.object(runner.os.path, "isfile", lambda path: True), \
                patch.object(runner.line_surfaces, "declared", lambda product: [module]), \
                patch.object(runner.line_surfaces, "sync_site", sync_site), \
                patch("pearnly_core.line.can_send", lambda: True), \
                patch.object(prune, "site_facts", lambda product, m: facts[fake.site]), \
                patch.object(prune, "delete", delete), \
                patch.object(prune, "_lock", lambda product: contextlib.nullcontext()), \
                patch.object(prune, "count", lambda product: remaining[fake.site]), \
                patch("builtins.print", lambda text, **k: lines.append(text)):
            code = runner.main([*argv[:1], "--product", "erp", *argv[1:]])
        self.lines = lines
        pruned = [json.loads(line.removeprefix("PRUNE ")) for line in lines if line.startswith("PRUNE ")]
        return code, json.loads(lines[-1].removeprefix("SUMMARY ")), pruned

    def test_prune_is_a_rehearsal_unless_applied_and_reads_back_after_deleting(self):
        sites = {"testerp.pearnly.com": {"pearnly_product": "erp"}, "gize.pearnly.com": {"pearnly_product": "erp"},
                 "ris.pearnly.com": {"pearnly_product": "dms"}}
        facts = {"testerp.pearnly.com": {"channel": "C1", "keep": {"m1"}, "menus": {"m1": "pearnly-erp-a", "m2": "pearnly-erp-b"}},
                 "gize.pearnly.com": {"channel": "C2", "keep": {"m9"}, "menus": {"m9": "pearnly-erp-z"}}}
        self.deleted = []
        code, summary, pruned = self.prune_main(sites, facts, "prune")
        self.assertEqual((code, self.deleted, summary["deleted"]), (0, [], 0))
        self.assertEqual(summary["channels"]["C1"]["deletable"], 1)
        self.assertEqual(pruned[0]["names"], ["pearnly-erp-b"])
        code, summary, pruned = self.prune_main(sites, facts, "prune", "--apply")
        self.assertEqual((code, self.deleted, summary["deleted"]), (0, [("testerp.pearnly.com", ["m2"])], 1))
        self.assertEqual({k: pruned[0][k] for k in ("before", "in_use", "deleted", "after")},
                         {"before": 2, "in_use": 1, "deleted": 1, "after": 1})
        self.deleted.clear()
        # --site 只限定清理哪个频道；保留集合仍读全部站点（共用频道的另一站正在用的不会被删）
        facts["gize.pearnly.com"] = {"channel": "C1", "keep": {"m2"}, "menus": {"m1": "pearnly-erp-a", "m2": "pearnly-erp-b"}}
        code, summary, _ = self.prune_main(sites, facts, "prune", "--site", "testerp.pearnly.com", "--apply")
        self.assertEqual((code, self.deleted), (0, []))
        self.assertEqual(summary["channels"]["C1"]["sites"], ["gize.pearnly.com", "testerp.pearnly.com"])
        facts["gize.pearnly.com"] = {"channel": "C2", "keep": {"m9"}, "menus": {"m9": "pearnly-erp-z"}}
        sites["vision.pearnly.com"] = {"pearnly_product": "erp", "__broken": True}
        code, summary, _ = self.prune_main(sites, facts, "prune", "--apply")
        self.assertEqual((code, self.deleted), (1, []))
        self.assertEqual(summary["unreadable"], ["vision.pearnly.com"])

    def test_sync_prunes_test_channels_first_then_formal_ones_and_logs_counts(self):
        """用户 12-03：每次部署发布回读一致后自动删旧套；测试租户的频道先删（演练），正式租户的后删；没走完的站点所在频道不删。"""
        sites = {name: {"pearnly_product": "erp"} for name in ("gize.pearnly.com", "testerp.pearnly.com", "vision.pearnly.com")}
        facts = {"testerp.pearnly.com": {"channel": "C1", "keep": {"a"}, "menus": {"a": "pearnly-erp-a", "b": "pearnly-erp-b"}},
                 "gize.pearnly.com": {"channel": "C2", "keep": {"c"}, "menus": {"c": "pearnly-erp-c", "d": "pearnly-erp-d"}},
                 "vision.pearnly.com": {"channel": "C3", "keep": {"e"}, "menus": {"e": "pearnly-erp-e", "f": "pearnly-erp-f"}}}
        self.deleted = []
        code, summary, pruned = self.prune_main(sites, facts, "sync", sync_fails={"vision.pearnly.com"})
        self.assertEqual(code, 1, "vision failed to sync")
        self.assertEqual(self.deleted, [("testerp.pearnly.com", ["b"]), ("gize.pearnly.com", ["d"])])
        self.assertEqual([row["channel"] for row in pruned], ["C1", "C2", "C3"])
        self.assertIn("sync did not finish", pruned[2]["skip"])
        self.assertEqual((pruned[0]["before"], pruned[0]["after"]), (2, 1))
        self.assertEqual(summary["pruned"]["deleted"], 2)
        self.assertTrue(self.lines.index(next(l for l in self.lines if l.startswith("PRUNE "))) >
                        self.lines.index(next(l for l in self.lines if l.startswith("SITE "))), "prune runs after every site synced")

    def test_a_channel_the_deploy_did_not_publish_to_deletes_up_to_the_idle_cap(self):
        """12-10 走查 O8：12-05、12-10 两次部署 ERP 都没发布，配额没动却仍每频道只删 35 套，积压要四次部署。
        这次在该频道发布了 → 最多 PER_RUN（给发布留配额）；没发布 → 最多 PER_IDLE（LINE 删富菜单每频道每小时 100 次以内）。"""
        from pearnly_core.line_surfaces import prune

        self.assertLess(prune.PER_RUN, prune.PER_IDLE)
        self.assertLessEqual(prune.PER_IDLE, 90)
        menus = {f"x{i}": f"pearnly-erp-{i}" for i in range(140)}
        sites = {name: {"pearnly_product": "erp"} for name in ("testerp.pearnly.com", "gize.pearnly.com", "vision.pearnly.com")}
        facts = {site: {"channel": channel, "keep": {"x0"}, "menus": dict(menus)}
                 for site, channel in (("testerp.pearnly.com", "C1"), ("gize.pearnly.com", "C2"), ("vision.pearnly.com", "C3"))}
        self.deleted = []
        code, summary, pruned = self.prune_main(sites, facts, "sync", published={"gize.pearnly.com"})
        self.assertEqual(code, 0)
        got = {site: len(ids) for site, ids in self.deleted}
        self.assertEqual(got, {"testerp.pearnly.com": prune.PER_IDLE, "gize.pearnly.com": prune.PER_RUN,
                               "vision.pearnly.com": prune.PER_IDLE})
        self.assertEqual({row["channel"]: row["limit"] for row in pruned},
                         {"C1": prune.PER_IDLE, "C2": prune.PER_RUN, "C3": prune.PER_IDLE})
        self.assertEqual({row["channel"]: row["left"] for row in pruned},
                         {"C1": 139 - prune.PER_IDLE, "C2": 139 - prune.PER_RUN, "C3": 139 - prune.PER_IDLE})
        # 单独跑 prune --apply（部署之外，没有发布）：同样按 PER_IDLE
        self.deleted = []
        self.prune_main(sites, facts, "prune", "--site", "vision.pearnly.com", "--apply")
        self.assertEqual([len(ids) for _site, ids in self.deleted], [prune.PER_IDLE])

    def test_formal_channels_wait_for_a_clean_rehearsal_and_the_guard_stops_a_full_wipe(self):
        sites = {name: {"pearnly_product": "erp"} for name in ("gize.pearnly.com", "testerp.pearnly.com")}
        facts = {"testerp.pearnly.com": {"channel": "C1", "keep": {"a"}, "menus": {"a": "pearnly-erp-a", "b": "pearnly-erp-b"}},
                 "gize.pearnly.com": {"channel": "C2", "keep": {"c"}, "menus": {"c": "pearnly-erp-c", "d": "pearnly-erp-d"}}}
        self.deleted = []
        code, summary, pruned = self.prune_main(sites, facts, "sync", failing_delete={"testerp.pearnly.com"})
        self.assertEqual(code, 1)
        self.assertEqual(self.deleted, [("testerp.pearnly.com", ["b"])], "gize waits for the rehearsal")
        self.assertIn("test tenants", summary["pruned"]["skipped"]["C2"])
        self.assertIn("prune C1", summary["failed"])
        # 正在用的一套都读不到（多半读漏了）：不删，报错
        facts["testerp.pearnly.com"]["keep"] = {"zzz"}
        self.deleted = []
        code, summary, pruned = self.prune_main(sites, facts, "sync")
        self.assertEqual((code, self.deleted), (1, []))
        self.assertIn("guard", summary["failed"]["prune C1"])
        self.assertIn("test tenants", summary["pruned"]["skipped"]["C2"])
        self.assertIn("C1", summary["pruned"]["channels"])
        # 当前配置引用的编号不在频道列表里（列表读漏了）：不删
        facts["testerp.pearnly.com"].update(keep={"a"}, current={"a", "gone"})
        self.deleted = []
        code, summary, _ = self.prune_main(sites, facts, "sync")
        self.assertEqual((code, self.deleted), (1, []))
        self.assertIn("1 referenced but not listed", summary["failed"]["prune C1"])
        # 开户还没发布完的站点（配置空）所在频道不删
        facts["testerp.pearnly.com"].update(current={"a"}, published=False)
        code, summary, _ = self.prune_main(sites, facts, "sync")
        self.assertEqual(self.deleted, [("gize.pearnly.com", ["d"])])
        self.assertIn("not published yet", summary["pruned"]["skipped"]["C1"])

    def test_prune_stops_at_line_quota_and_caps_each_run(self):
        """LINE 建 / 删富菜单每频道每小时合计 100 次（12-03 窗口 5 实测一口气删 149 套几乎全 429）：
        删除碰到 429 立即停（不等、不算失败），一次部署每个频道最多删 PER_RUN 套。"""
        from pearnly_core.line_surfaces import prune, rich_menu

        calls, slept = [], []
        quota = Response({}, status=429)
        quota.text = '{"message":"The API rate limit has been exceeded. Try again later."}'

        def request(method, url, **kwargs):
            calls.append(url.rsplit("/", 1)[-1])
            return quota if len(calls) > 3 else Response({})

        with patch.object(rich_menu.line, "can_send", lambda: True), patch.object(rich_menu.line, "request", request), \
                patch("pearnly_core.line_surfaces.rich_menu.time.sleep", slept.append):
            done = prune.delete(["m1", "m2", "m3", "m4", "m5"])
            self.assertEqual((done["deleted"], done["failed"], done["rate_limited"]), (3, {}, True))
            self.assertEqual((calls, slept), (["m1", "m2", "m3", "m4"], []), "stops at the first 429 without waiting")
            # 发布这类必须做完的调用：429 按补令牌的速度等（约 36 秒一个），不是 2 / 5 / 15 秒
            calls.extend(["busy"] * 5)  # 之后每次都 429
            with self.assertRaises(rich_menu.RichMenuError):
                rich_menu.call("POST", "richmenu", body={})
            self.assertEqual(slept, list(rich_menu.RATE_DELAYS))
        gone = []
        with patch.object(prune, "_lock", lambda product: contextlib.nullcontext()), \
                patch.object(prune, "site_facts", lambda product, module: {"keep": set()}), \
                patch.object(prune, "delete", lambda ids: gone.extend(ids) or {"deleted": len(ids), "failed": {}}):
            prune.delete_unused("erp", object(), [f"m{i}" for i in range(100)])
        self.assertEqual(len(gone), prune.PER_RUN)
        # 删完了、释放锁时出错：照样报删了几套（不能写成 0）
        class Lost:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                raise RuntimeError("LockNotOwnedError: Cannot release a lock that's no longer owned")

        with patch.object(prune, "_lock", lambda product: Lost()), \
                patch.object(prune, "site_facts", lambda product, module: {"keep": set()}), \
                patch.object(prune, "delete", lambda ids: {"deleted": len(ids), "failed": {}, "rate_limited": False}):
            done = prune.delete_unused("erp", object(), ["a", "b"])
        self.assertEqual(done["deleted"], 2)
        self.assertIn("LockNotOwnedError", done["lock_error"])

    def test_the_delete_rereads_what_is_in_use_under_the_publish_lock(self):
        """计划与真删之间发布切了配置：此刻新引用的不删；锁与发布同一把。"""
        from pearnly_core.line_surfaces import prune

        taken, gone = [], []
        lock = MagicMock(__enter__=lambda self: taken.append("in"), __exit__=lambda self, *a: taken.append("out"))
        store = MagicMock(make_key=lambda key: key, lock=lambda key, **kw: taken.append(key) or lock)
        with patch("pearnly_core.execution.state.store", lambda: store), \
                patch.object(prune, "site_facts", lambda product, module: {"keep": {"b"}}), \
                patch.object(prune, "delete", lambda ids: gone.extend(ids) or {"deleted": len(ids), "failed": {}}):
            prune.delete_unused("erp", object(), ["a", "b", "c"])
        self.assertEqual(gone, ["a", "c"])
        self.assertEqual(taken, ["pearnly:erp:publish-menu", "in", "out"])

    def test_apply_only_goes_with_prune(self):
        with self.assertRaises(SystemExit):
            runner.main(["sync", "--product", "erp", "--apply"])

    def test_all_clean_exits_zero(self):
        code, summary = self.run_main({
            "a.test": {"pearnly_product": "cowork", "__rows": {"rich_menu": {"behind": [], "missing": [], "ok": True}}},
        })
        self.assertEqual((code, summary["failed"], summary["drift"]), (0, {}, []))


if __name__ == "__main__":
    unittest.main()
