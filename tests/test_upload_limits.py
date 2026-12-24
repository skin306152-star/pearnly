"""上传大小各层对齐（11-10 压测：CC 说一份最多 30MB，27.7MB 的 50 页扫描 PDF 在约 25MB 处被回 413，页面只说「出错了」）。

一份文件从浏览器到站点要过好几层，每层各有上限，最紧的那层说了算：
- Cloudflare 免费版 100MB（不在本仓）；
- 宿主机 nginx（开户写的租户站配置，`provision-agent.nginx`，部署时 `refresh-tenant-nginx.py` 按模板重写）；
- 容器 nginx（镜像默认 `CLIENT_MAX_BODY_SIZE=50m`）；
- Frappe：除它自己的 `upload_file` 外，**整个请求体**按 bench 配置 `max_file_size` 收，没配就是 25MB
  （`frappe/app.py` 的 `init_request`，在任何钩子之前就解析表单，所以只能靠配置，不能在接口里放宽）；
- 接口自己：一份文件最多 `originals.rules.UPLOAD_MAX_BYTES`。
请求体比文件多一层 multipart 外壳（分隔行、字段名、文件名），所以 Frappe 与 nginx 按 `UPLOAD_REQUEST_MAX_BYTES` 收。
放不进共用层的几处（零依赖的 CC 契约、前端、宿主机脚本）各写一份数字，这里逐个核对等于共用层那一个。
超限时页面照实说「文件超过 44 MB」（四语词条 `upload.tooLarge`），浏览器先比一次大小、不白传 30 秒。
"""
import importlib.util
import json
import pathlib
import re
import shutil
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
FRONTEND = ROOT / "frontend/assistant"
MIB = 1024 * 1024
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rules = _load("upload_limits_rules", CORE / "originals/rules.py")


def _multipart_overhead(fields: dict, filename: str) -> int:
    """浏览器 FormData 的写法（Chrome：`----WebKitFormBoundary` + 16 位）除去文件字节以外的长度。"""
    boundary = "----WebKitFormBoundary" + "A" * 16
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n' for key, value in fields.items()]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                 "Content-Type: application/pdf\r\n\r\n")
    parts.append(f"\r\n--{boundary}--\r\n")
    return len("".join(parts).encode("utf-8"))


class SharedLimitTests(unittest.TestCase):
    def test_one_limit_for_a_file_people_hand_in(self):
        self.assertEqual(rules.UPLOAD_MAX_BYTES, 44 * MIB)
        contracts = _load("upload_limits_contracts", CORE / "assistant/contracts.py")
        self.assertEqual(contracts.UPLOAD_MAX_BYTES, rules.UPLOAD_MAX_BYTES)
        # 代录资料区与 ERP 对话收单直接用共用层那一个（ERP 原来 20MB：对话里收下的 20–30MB 文件交识别时被拒）
        for path, name in ((CORE / "express_operator/api.py", "UPLOAD_MAX"), (ERP / "integrations/intake.py", "MAX_BYTES")):
            text = path.read_text(encoding="utf-8")
            self.assertRegex(text, r"from pearnly_core\.originals\.rules import [^\n]*\bUPLOAD_MAX_BYTES\b", path.name)
            self.assertRegex(text, rf"(?m)^{name} = UPLOAD_MAX_BYTES$", path.name)
        # 页面的数由服务端写进来（同一个来源），前端不另写一份
        page = (CORE / "www/assistant.py").read_text(encoding="utf-8")
        self.assertIn("from pearnly_core.originals.rules import UPLOAD_MAX_BYTES", page)
        self.assertIn("context.upload_max_bytes = UPLOAD_MAX_BYTES", page)
        self.assertIn("window.pearnly_upload_max_bytes = {{ upload_max_bytes | int }};",
                      (CORE / "www/assistant.html").read_text(encoding="utf-8"))
        script = (FRONTEND / "src/lib/frappe.ts").read_text(encoding="utf-8")
        self.assertIn("Number(window.pearnly_upload_max_bytes)", script)
        self.assertNotRegex(script, r"\b30 \* 1024 \* 1024\b", "前端不写死上限")

    def test_web_upload_boxes_read_the_shared_limit(self):
        """12-03 用户批：ERP 网页 20MB → 共用层同一个数（启动信息 `pearnly_upload_max_bytes`），不再各写一份。"""
        boot = (CORE / "desk/upload.py").read_text(encoding="utf-8")
        self.assertIn("boot.pearnly_upload_max_bytes = UPLOAD_MAX_BYTES", boot)
        for name in ("purchase-entry.js", "sales-entry.js", "stock-entry.js"):
            text = (ERP / "public/desk" / name).read_text(encoding="utf-8")
            self.assertIn("max_file_size: frappe.boot.pearnly_upload_max_bytes", text, name)
            self.assertNotRegex(text, r"20 \* 1024 \* 1024", name)
        originals = (ERP / "recognition/originals.py").read_text(encoding="utf-8")
        self.assertRegex(originals, r"(?m)^MAX_BYTES = UPLOAD_MAX_BYTES\b")
        # Cowork：413 是站点请求体上限挡下的，照实说共用层的数（原来写 100 MiB，实际 44MB 就挡）
        for name in ("post-file.js", "intake-upload.js"):
            text = (ROOT / "apps/pearnly_cowork/pearnly_cowork/public/desk" / name).read_text(encoding="utf-8")
            line = next(row for row in text.splitlines() if "=== 413" in row)
            self.assertIn('__("upload.tooLarge", [Math.floor(frappe.boot.pearnly_upload_max_bytes / (1024 * 1024))])', line, name)
        # Cowork 网页直传（不经站点请求体、413 拦不到）：按原件存储上限收（12-03 主会话定维持 100 MiB），提示用同一词条、数从共用层读
        for name in ("files/service.py", "files/guard.py"):
            text = (ROOT / "apps/pearnly_cowork/pearnly_cowork" / name).read_text(encoding="utf-8")
            self.assertIn("MAX_FILE_BYTES", text, name)
            self.assertIn('_("upload.tooLarge").format(', text, name)
            self.assertNotIn("100 MiB", text, name)

    def test_pdf_pages_are_read_to_the_last_segment(self):
        """页数上限 = 分段读一定读得完的页数（12-03：50 → 128，段数 16 → 24）。一页一票时每段从本段最后一张单重读，净推进
        ``PAGES_PER_CALL - 1`` 页；上限的文件在最坏的这种排法下也读得完，不会读到一半整份拒收。"""
        engine = (CORE / "claude_ocr/engine.py").read_text(encoding="utf-8")
        segments = (CORE / "claude_ocr/segments.py").read_text(encoding="utf-8")
        per_call = int(re.search(r"(?m)^PAGES_PER_CALL = (\d+)$", engine).group(1))
        most = int(re.search(r"(?m)^MAX_SEGMENTS = (\d+)$", segments).group(1))
        self.assertEqual(rules.MAX_PDF_PAGES, 128)
        self.assertGreaterEqual(most * (per_call - 1) + 1, rules.MAX_PDF_PAGES)
        background = (ERP / "recognition/background.py").read_text(encoding="utf-8")
        self.assertRegex(background, r"(?m)^JOB_TIMEOUT = 3600\b")

    def test_a_tiff_and_a_large_upload_can_be_previewed(self):
        """收下的 TIFF 也看得到（浏览器显示不了，服务端画；12-03 拼车 E7 F3「无法加载预览」），预览不再按 20MB 拒。"""
        for side, api in (("purchase", "api_purchase_file_page"), ("sales", "api_sale_file_page")):
            viewer = (ERP / f"public/desk/{side}-viewer.js").read_text(encoding="utf-8")
            self.assertIn("/\\.(pdf|tiff?)$/i.test(row.file_name || row.file_url)", viewer, side)
            self.assertIn(api, viewer, side)
        for package in ("purchasing", "sales"):
            preview = (ERP / package / "preview.py").read_text(encoding="utf-8")
            self.assertIn('found["kind"] not in ("pdf", "image")', preview, package)
            self.assertIn("len(content) > UPLOAD_MAX_BYTES", preview, package)
            self.assertIn('checks.render_page("image", content, number)', preview, package)
            self.assertNotRegex(preview, r"20 \* 1024 \* 1024", package)

    def test_one_list_of_types_that_can_be_recognised(self):
        """能交识别的类型共用层一份（`RECOGNITION_TYPES`）：ERP 采购 / 销售识别读它，收 TIFF / BMP / GIF；对话附件同样收。"""
        for ext in (".tif", ".tiff", ".bmp", ".gif", ".webp", ".png", ".jpg", ".jpeg", ".pdf"):
            self.assertTrue(rules.recognition_type("a" + ext.upper()), ext)
        self.assertIsNone(rules.recognition_type("a.xlsx"))
        self.assertTrue(set(rules.IMAGE_EXTENSIONS) <= set(rules.RECOGNITION_TYPES))
        for name in ("purchasing/recognition.py", "sales/recognition.py"):
            text = (ERP / name).read_text(encoding="utf-8")
            self.assertIn("mime = recognition_type(registered.filename(file))", text, name)
            self.assertNotIn("ALLOWED_TYPES", text, name)
        contracts = _load("upload_limits_contracts_types", CORE / "assistant/contracts.py")
        self.assertTrue({".tif", ".tiff", ".bmp"} <= contracts.UPLOAD_EXTENSIONS)

    def test_the_request_limit_leaves_room_for_the_multipart_envelope(self):
        # 最长的两种表单：对话附件（session_id + 文件）、代录资料区（公司 + 请求键 + 任务 + 文件）；文件名按 255 个泰文字算
        name = "ใ" * 251 + ".pdf"
        chat = _multipart_overhead({"session_id": "s" * 140}, name)
        operator = _multipart_overhead({"company": "c" * 140, "request_key": "upl_" + "0" * 32, "task": "t" * 140}, name)
        for overhead in (chat, operator):
            self.assertLessEqual(rules.UPLOAD_MAX_BYTES + overhead, rules.UPLOAD_REQUEST_MAX_BYTES)
        # 外壳只留够用的余量，不借它把上限悄悄放大
        self.assertLessEqual(rules.UPLOAD_REQUEST_MAX_BYTES - rules.UPLOAD_MAX_BYTES, 2 * MIB)
        self.assertEqual(rules.UPLOAD_REQUEST_MAX_BYTES % MIB, 0, "nginx 按整 MB 写")


class BenchConfigTests(unittest.TestCase):
    def test_frappe_takes_the_request_limit_from_the_bench_config(self):
        limits = _load("upload_limits_bench", CORE / "originals/upload_limits.py")
        before = {"db_host": "mariadb", "workers": {"ocr": {"timeout": 600}}}
        after = limits.bench_values(before)
        self.assertEqual(after["max_file_size"], rules.UPLOAD_REQUEST_MAX_BYTES)
        self.assertEqual({k: v for k, v in after.items() if k != "max_file_size"}, before)
        self.assertNotIn("max_file_size", before, "不改传进来的那份")
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "common_site_config.json")
            path.write_text(json.dumps(before))
            path.chmod(0o640)
            limits.install(path)
            limits.install(path)  # 幂等
            self.assertEqual(json.loads(path.read_text()), after)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_every_bench_gets_the_request_limit(self):
        activate = (ROOT / "scripts/production/activate-product.sh").read_text(encoding="utf-8")
        line = '"${compose[@]}" run --rm --no-deps "$product-web" env/bin/python -m pearnly_core.originals.upload_limits'
        self.assertIn(line, activate, "生产三个产品激活时都写（不在按产品分的 if 里），迁移前、web 重启前")
        position = activate.index(line)
        self.assertNotIn("if [[", activate[activate.rindex("\n", 0, position):position])
        self.assertLess(position, activate.index('bench --site "$site" migrate'))
        self.assertLess(position, activate.index("up -d"))
        # 实验栈、测试机与线上同一个值
        for path in (ROOT / "scripts/regression/lab_init.py", ROOT / "infrastructure/testenv/finish-start.py"):
            self.assertIn("upload_limits.bench_values(", path.read_text(encoding="utf-8"), path.name)

    def _finish_start(self, with_module):
        """测试机收尾 `finish-start.configure()`：镜像里有 / 没有 `originals.upload_limits` 时各跑一次，返回写下的配置与日志。"""
        finish = _load("upload_limits_finish_start", ROOT / "infrastructure/testenv/finish-start.py")
        sites = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, sites)
        # 识别限额已在（不走写 Redis 那一段）
        (sites / "common_site_config.json").write_text(json.dumps({"pearnly_ocr_budget": {"concurrency": 8}}))
        finish.SITES = sites
        package = types.ModuleType("pearnly_core.originals")
        package.__path__ = []
        if with_module:
            package.upload_limits = _load("pearnly_core.originals.upload_limits", CORE / "originals/upload_limits.py")
        saved = {name: sys.modules.get(name) for name in ("pearnly_core.originals", "pearnly_core.originals.upload_limits")}
        sys.modules["pearnly_core.originals"] = package
        if not with_module:
            sys.modules.pop("pearnly_core.originals.upload_limits", None)
        self.addCleanup(lambda: [sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)
                                 for name, module in saved.items()])
        logged = []
        finish.log = logged.append
        finish.configure()
        return json.loads((sites / "common_site_config.json").read_text()), logged

    def test_the_test_machine_writes_the_limit_once_the_source_has_it(self):
        data, _logged = self._finish_start(with_module=True)
        self.assertEqual(data["max_file_size"], rules.UPLOAD_REQUEST_MAX_BYTES)

    def test_the_test_machine_starts_on_an_image_that_predates_the_limit(self):
        # 11-11：lab-start 先只用线上镜像起栈收尾、再挂实时源码；镜像比这个分支旧时收尾导入不到 upload_limits，整个 lab-start
        # 失败（域名没切）。没有就跳过、照常写其余配置，挂上实时源码后的那次收尾再写（与线上没换镜像时一样是 25MB）
        data, logged = self._finish_start(with_module=False)
        self.assertNotIn("max_file_size", data)
        self.assertEqual(data["pearnly_ocr_budget_redis"], "redis://redis-queue:6379/6")
        self.assertTrue(any("upload_limits" in line for line in logged), logged)


class ProxyTests(unittest.TestCase):
    def test_the_proxies_in_front_let_the_largest_request_through(self):
        agent = _load("upload_limits_provision_agent", ROOT / "infrastructure/production/provision-agent.py")
        sizes = re.findall(r"client_max_body_size (\d+)m;", agent.nginx("acme.pearnly.com", "cowork", True))
        self.assertEqual(sizes, [str(rules.UPLOAD_REQUEST_MAX_BYTES // MIB)], "租户站与 Frappe 同一个请求体上限")
        # 容器 nginx 用镜像默认的 50m：编排里不得设得更小
        for compose in (ROOT / "infrastructure/production/compose.yml", ROOT / "infrastructure/compose/regression-lab.yml"):
            for value in re.findall(r"CLIENT_MAX_BODY_SIZE[=:]\s*\"?(\d+)m", compose.read_text(encoding="utf-8")):
                self.assertGreaterEqual(int(value) * MIB, rules.UPLOAD_REQUEST_MAX_BYTES, compose.name)
        # 原件交甲骨文存（base64 装进 JSON，约 4/3）：甲骨文服务收得下最大的一份
        server = (CORE / "claude_ocr/server.py").read_text(encoding="utf-8")
        limit = int(re.search(r"MAX_BODY = (\d+) \* 1024 \* 1024", server).group(1)) * MIB
        self.assertLess(-(-rules.UPLOAD_MAX_BYTES // 3) * 4 + 4096, limit)
        self.assertLessEqual(rules.UPLOAD_MAX_BYTES, rules.MAX_FILE_BYTES, "识别收得下的才让传")


class OriginalPutMemoryTests(unittest.TestCase):
    """11-10 实测（生产镜像，40MB 一份）：存原件交甲骨文时 base64 文本、json.dumps、编码成字节各复制一份，网页进程瞬时多 132MB；
    代录上传时与传引擎（+74MB）同时发生。Cowork 网页容器平时就在上限的 99%。请求体改成读的时候才按段编码。"""

    def setUp(self):
        self.sent = []
        client = types.ModuleType("pearnly_core.claude_ocr.client")
        client.internal = lambda path, body, timeout=None: self.sent.append((path, body, timeout)) or {"status": "ok"}
        package = types.ModuleType("pearnly_core.claude_ocr")
        package.client = client
        self.saved = {name: sys.modules.get(name) for name in ("pearnly_core.claude_ocr", "pearnly_core.claude_ocr.client")}
        sys.modules.update({"pearnly_core.claude_ocr": package, "pearnly_core.claude_ocr.client": client})
        self.oracle = _load("upload_limits_oracle", CORE / "originals/oracle.py")

    def tearDown(self):
        for name, module in self.saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def _drain(self, body, size=8192):
        parts = []
        while True:
            part = body.read(size)
            if not part:
                return b"".join(parts)
            parts.append(part)

    def test_the_original_goes_to_oracle_as_a_stream_with_the_same_json(self):
        import base64
        import os

        for size in (0, 1, 2, 3, 3 * MIB - 1, 3 * MIB, 3 * MIB + 1, 7 * MIB + 5):
            content = os.urandom(size)
            self.sent.clear()
            self.oracle.put("t1/ab/cd.pdf", "ใบกำกับ.pdf", content)
            path, body, timeout = self.sent[0]
            self.assertEqual(path, "/v1/originals/put")
            self.assertTrue(hasattr(body, "read"), "交出去的是可读的流，不是装着整份 base64 的 dict")
            raw = self._drain(body)
            self.assertEqual(len(body), len(raw), "长度准确，requests 照常带 Content-Length")
            self.assertEqual(json.loads(raw), {"object": "t1/ab/cd.pdf", "filename": "ใบกำกับ.pdf",
                                               "data": base64.b64encode(content).decode()}, size)
            self.assertEqual(timeout, (5, 180))

    def test_a_forty_megabyte_original_is_sent_without_holding_its_base64(self):
        import os
        import tracemalloc

        content = os.urandom(40 * MIB)
        self.oracle.put("t1/ab/cd.pdf", "a.pdf", content)
        body = self.sent[0][1]
        tracemalloc.start()
        try:
            total = 0
            while True:
                part = body.read(8192)
                if not part:
                    break
                total += len(part)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertGreater(total, 53 * MIB)
        self.assertLess(peak, 16 * MIB, "原来整份 base64 + JSON 要多占 130MB 以上")

    def test_the_oracle_client_sends_a_stream_as_the_request_body(self):
        posted = []
        stubs = {}
        for name in ("engine", "pages", "segments"):
            stubs[name] = types.ModuleType(f"pearnly_core.claude_ocr.{name}")
        package = sys.modules["pearnly_core.claude_ocr"]
        for name, module in stubs.items():
            setattr(package, name, module)
            sys.modules[f"pearnly_core.claude_ocr.{name}"] = module
        frappe = sys.modules.get("frappe") or types.ModuleType("frappe")
        frappe.logger = getattr(frappe, "logger", lambda *a, **k: types.SimpleNamespace(warning=lambda *a, **k: None))
        saved = sys.modules.get("frappe")
        saved_requests = sys.modules.get("requests")
        requests = types.ModuleType("requests")
        requests.RequestException = type("RequestException", (Exception,), {})
        sys.modules["frappe"], sys.modules["requests"] = frappe, requests
        try:
            client = _load("upload_limits_client", CORE / "claude_ocr/client.py")
            session = types.SimpleNamespace(post=lambda url, **kwargs: posted.append((url, kwargs)) or types.SimpleNamespace(
                status_code=200, json=lambda: {"status": "ok"}))
            client._session = lambda: (session, "https://oracle.test")
            body = self.oracle.JsonUpload({"object": "o"}, b"abc")
            client.internal("/v1/originals/put", body, timeout=(5, 180))
            client.internal("/v1/originals/inspect", {"object": "o"})
        finally:
            for name in stubs:
                sys.modules.pop(f"pearnly_core.claude_ocr.{name}", None)
            for name, module in (("frappe", saved), ("requests", saved_requests)):
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        (url, stream), (_, plain) = posted
        self.assertEqual(url, "https://oracle.test/v1/originals/put")
        self.assertIs(stream["data"], body)
        self.assertEqual(stream["headers"], {"Content-Type": "application/json"})
        self.assertNotIn("json", stream)
        self.assertEqual(plain["json"], {"object": "o"})  # 其余内部调用照旧


class MessageTests(unittest.TestCase):
    def test_too_large_says_the_limit_in_four_languages(self):
        rows = [line.split("\t") for line in (CORE / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()]
        row = next((r for r in rows if r[-1] == "upload.tooLarge"), None)
        self.assertIsNotNone(row, "共用层词条 upload.tooLarge")
        en, zh, th, ja = row[:4]
        self.assertEqual(en, "File is larger than {0} MB")
        self.assertEqual(zh, "文件超过 {0} MB")
        for text in (th, ja):
            self.assertIn("{0} MB", text)
        frappe = types.ModuleType("frappe")
        frappe._ = lambda key: en if key == "upload.tooLarge" else key
        saved = sys.modules.get("frappe")
        sys.modules["frappe"] = frappe
        try:
            limits = _load("upload_limits_message", CORE / "originals/upload_limits.py")
            self.assertEqual(limits.too_large(), "File is larger than 44 MB")
        finally:
            if saved is None:
                sys.modules.pop("frappe", None)
            else:
                sys.modules["frappe"] = saved

    def test_the_upload_endpoints_say_too_large_instead_of_a_generic_refusal(self):
        upload = (CORE / "assistant/files.py").read_text(encoding="utf-8").split("def _upload(", 1)[1].split("\ndef ", 1)[0]
        # 11-12 起文件不读成 bytes（ADR-028 第 2 步）：先量大小，超了照样说多大，再查文件名
        check = ("if size > contracts.UPLOAD_MAX_BYTES:\n        from pearnly_core.originals import upload_limits\n\n"
                 "        frappe.throw(upload_limits.too_large())")
        self.assertIn(check, upload)
        self.assertLess(upload.index(check), upload.index("contracts.upload_name"))
        intake = (CORE / "express_operator/api.py").read_text(encoding="utf-8").split("def intake(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("content = local_file.from_upload(incoming, UPLOAD_MAX, frappe.request)\n    if content is None:\n"
                      "        frappe.throw(upload_limits.too_large())", intake)



class FilesStayOnDisk(unittest.TestCase):
    """ADR-028 第 2 步：四个上传口不再把文件整份读成 bytes，按块落盘后往下传（实测在 `tests/test_upload_files_on_disk.py`，镜像里跑）。"""

    def _body(self, path, function):
        return (ROOT / path).read_text(encoding="utf-8").split(f"def {function}(", 1)[1].split("\ndef ", 1)[0]

    def test_cc_attachments_go_to_the_kept_copy_first_and_everything_reads_it(self):
        upload = self._body("apps/pearnly_core/pearnly_core/assistant/files.py", "_upload")
        self.assertNotIn("stream.read(contracts.UPLOAD_MAX_BYTES", upload)
        self.assertLess(upload.index("content = _keep(row, upload_id, name, content)"), upload.index("api.upload(name, content, mime)"))
        self.assertLess(upload.index("content = _keep("), upload.index("_operator_take(row, upload_id, name, size)"))

    def test_operator_materials_and_cowork_intake_land_on_disk(self):
        self.assertIn("content = local_file.from_upload(incoming, UPLOAD_MAX, frappe.request)",
                      self._body("apps/pearnly_core/pearnly_core/express_operator/api.py", "intake"))
        self.assertIn("content = local_file.from_upload(incoming, service.MAX_BYTES, frappe.request)",
                      self._body("apps/pearnly_cowork/pearnly_cowork/files/api.py", "upload"))
        for path, function in (("apps/pearnly_core/pearnly_core/express_operator/api.py", "intake"),
                               ("apps/pearnly_cowork/pearnly_cowork/files/api.py", "upload")):
            self.assertNotIn("incoming.stream.read(", self._body(path, function))

    def test_a_file_from_a_folder_is_handed_on_from_disk(self):
        self.assertIn("request_service.result_file(request)",
                      self._body("apps/pearnly_cowork/pearnly_cowork/folder_intake/fetch.py", "content"))


NODE = shutil.which("node")
ESBUILD = FRONTEND / "node_modules/esbuild/lib/main.js"

PAGE = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createAttachmentAdapter } from "@/lib/managed-agents/attachments";
import { uploadMethod } from "@/lib/frappe";

const g = globalThis as any;
const UPLOAD_MAX_BYTES = 44 * 1024 * 1024;
g.pearnly_upload_max_bytes = UPLOAD_MAX_BYTES;  // 服务端写进页面的那个数
g.URL.createObjectURL = () => "blob:local";
const calls: string[] = [];
const refused: string[] = [];
const sessions: string[] = [];  // 建 / 取会话的次数：拒收的不该建会话
const run = async (file: File) => {
  const adapter = createAttachmentAdapter(async () => { sessions.push("s1"); return "s1"; }, (message) => refused.push(message));
  const steps: any[] = [];
  for await (const step of adapter.add!({ file }) as any) steps.push(step.status);
  return steps;
};
const big = (bytes: number) => {
  const file = new File([new Uint8Array(8)], "scan-50.pdf", { type: "application/pdf" });
  Object.defineProperty(file, "size", { value: bytes });
  return file;
};
"""


@unittest.skipUnless(NODE and ESBUILD.exists(), "需要 node 与前端依赖（npm ci --prefix frontend/assistant）")
class PageTests(unittest.TestCase):
    def run_page(self, body, lang="en"):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_assistant_ui import run_ts

        run_ts(PAGE + body, lang=lang)

    def test_a_file_over_the_limit_is_refused_when_picked_and_never_becomes_a_card(self):
        # 主会话 11-12（C3）：超限的选中 / 拖入 / 粘贴那一刻就拒收——不进输入框、不生成附件卡、不建会话、不上传，原因交给
        # 输入框上方那一行。以前留一张失败卡：发送时重传必败，整条发不出，不删卡就永远发不出（11-11 发布核查）
        self.run_page(r"""
g.fetch = async (url: string) => { calls.push(String(url)); throw new Error("must not upload"); };
const steps = await run(big(UPLOAD_MAX_BYTES + 1));
assert.deepEqual(steps, []);
assert.deepEqual(refused, ["File is larger than 44 MB"]);
assert.deepEqual([calls, sessions], [[], []]);
g.done();
""")
        self.run_page(r"""
g.fetch = async () => { throw new Error("must not upload"); };
assert.deepEqual(await run(big(UPLOAD_MAX_BYTES + 1)), []);
assert.deepEqual(refused, ["文件超过 44 MB"]);
g.done();
""", lang="zh")

    def test_files_that_can_never_upload_are_refused_when_picked(self):
        # 按类：空文件、服务端不收的类型（清单由服务端写进页面，同上限一个来源）同样选中时拒收、不留失败卡；
        # 一次选几个时没问题的照常加入
        self.run_page(r"""
g.pearnly_upload_extensions = [".pdf", ".png", ".heic"];
g.fetch = async (url: string) => { calls.push(String(url)); return { ok: true, status: 200, json: async () => ({ message: {
  fileId: "upl_1", filename: "ok.pdf", mountPath: "/mnt/session/uploads/upl_1/ok.pdf", size_bytes: 8 } }) }; };
const file = (name: string, bytes = 8, type = "") => new File([new Uint8Array(bytes)], name, { type });
assert.deepEqual(await run(file("empty.pdf", 0, "application/pdf")), []);
assert.deepEqual(await run(file("photo.bmp", 8, "image/bmp")), []);
assert.deepEqual(await run(file("noext", 8)), []);
assert.deepEqual(refused, ["File is empty", "File type not supported", "File type not supported"]);
assert.deepEqual([calls, sessions], [[], []]);
assert.deepEqual((await run(file("OK.PDF", 8, "application/pdf"))).map((s: any) => s.type), ["running", "requires-action"]);
assert.deepEqual((await run(file("IMG_1.HEIC", 8, "image/heic"))).map((s: any) => s.type), ["running", "requires-action"]);
assert.equal(refused.length, 3);
// 页面没写清单（旧页面缓存）：不在页面先拦类型
delete g.pearnly_upload_extensions;
assert.deepEqual((await run(file("photo.bmp", 8, "image/bmp"))).map((s: any) => s.type), ["running", "requires-action"]);
g.done();
""")

    def test_the_page_gets_the_accepted_types_from_the_server(self):
        page = (CORE / "www/assistant.py").read_text(encoding="utf-8")
        self.assertIn("context.upload_extensions = sorted(contracts.UPLOAD_EXTENSIONS)", page)
        self.assertIn("window.pearnly_upload_extensions = {{ upload_extensions | tojson }};",
                      (CORE / "www/assistant.html").read_text(encoding="utf-8"))
        script = (FRONTEND / "src/lib/frappe.ts").read_text(encoding="utf-8")
        self.assertIn("window.pearnly_upload_extensions", script)

    def test_a_file_at_the_limit_is_sent(self):
        self.run_page(r"""
g.fetch = async (url: string) => { calls.push(String(url)); return { ok: true, status: 200, json: async () => ({ message: {
  fileId: "upl_1", filename: "scan-50.pdf", mountPath: "/mnt/session/uploads/upl_1/scan-50.pdf", size_bytes: UPLOAD_MAX_BYTES, pages: 50 } }) }; };
const steps = await run(big(UPLOAD_MAX_BYTES));
assert.deepEqual(steps.map((s: any) => s.type), ["running", "requires-action"]);
assert.equal(calls.length, 1);
g.done();
""")

    def test_a_proxy_refusing_the_body_reads_as_too_large_not_something_went_wrong(self):
        # 413 是网关 / Frappe 回的 HTML，没有 _server_messages：照实说超限，不说「出错了」
        self.run_page(r"""
g.fetch = async () => ({ ok: false, status: 413, json: async () => { throw new SyntaxError("html"); } });
const steps = await run(big(1024));
assert.equal(steps.at(-1).type, "incomplete");
assert.equal(steps.at(-1).message, "File is larger than 44 MB");
await assert.rejects(uploadMethod("pearnly_core.express_operator.api.intake", { company: "c" }, big(1024)),
                     (err: any) => err.message === "File is larger than 44 MB");
g.done();
""")


if __name__ == "__main__":
    unittest.main()
