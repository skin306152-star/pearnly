"""假的识别模型（``scripts/scenarios/ocr_stub.py``，12-22）：不是改识别的测试用它，不调真识别。锁住：回的就是整理好的读法、同一份重读回同一个、
单页重读只回那一页、不是识别的请求不乱答；仓库里的样例与识别规格的字段一致。"""
import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core"), str(ROOT / "scripts/scenarios")]
import ocr_stub  # noqa: E402
from pearnly_core.claude_ocr import spec  # noqa: E402

SAMPLES = ROOT / "scripts/scenarios/ocr-readings"


class Stub(unittest.TestCase):
    def serve(self, *reads):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for number, read in enumerate(reads, 1):
            (Path(folder.name) / f"{number:02d}.json").write_text(json.dumps(read), encoding="utf-8")
        server = ThreadingHTTPServer(("127.0.0.1", 0), ocr_stub.handler(ocr_stub.Readings(folder.name)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}/v1/messages"

    def ask(self, *pages, schema=spec.VOUCHER_SCHEMA):
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(p).decode()}} for p in pages]
        body = {"model": "m", "messages": [{"role": "user", "content": content}], "output_config": {"format": {"schema": schema}}}
        with urllib.request.urlopen(urllib.request.Request(self.url, json.dumps(body).encode()), timeout=10) as response:
            events = [json.loads(line[6:]) for line in response.read().decode().splitlines() if line.startswith("data: ")]
        return json.loads("".join(e["delta"]["text"] for e in events if e["type"] == "content_block_delta"))

    def test_each_file_takes_the_next_reading_and_keeps_it(self):
        self.serve({"documents": [{"page": 1, "total": "1"}, {"page": 2, "total": None}]}, {"documents": [{"page": 1, "total": "3"}]})
        first = self.ask(b"a1", b"a2")
        self.assertEqual([d["total"] for d in first["documents"]], ["1", ""])  # 没印的与真模型一样是空串
        self.assertEqual(self.ask(b"b1")["documents"][0]["total"], "3")
        self.assertEqual(self.ask(b"a1", b"a2"), first)
        self.assertEqual(self.ask(b"a2")["documents"], [{"page": 1, "total": ""}])  # 单页重读：只有那一页，页号从 1 数
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.ask(b"c1")
        self.assertEqual(caught.exception.code, 400)

    def test_only_recognition_is_answered(self):
        self.serve({"documents": []})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.ask(b"a", schema={"type": "object", "properties": {"title": {}}})
        self.assertEqual(caught.exception.code, 404)

    def test_the_samples_follow_the_recognition_schema(self):
        def check(value, schema, path):
            if schema.get("type") == "object":
                self.assertEqual(set(value), set(schema["properties"]), path)
                for key, item in value.items():
                    check(item, schema["properties"][key], f"{path}.{key}")
            elif schema.get("type") == "array":
                for item in value:
                    check(item, schema["items"], path + "[]")
            elif "enum" in schema:
                self.assertIn("" if value is None else value, schema["enum"], path)

        files = sorted(SAMPLES.glob("*.json"))
        self.assertTrue(files)
        for path in files:
            check(json.loads(path.read_text(encoding="utf-8")), spec.VOUCHER_SCHEMA, path.name)


class RealModelKey(unittest.TestCase):
    """本机栈接真模型要明给测试密钥；线上识别服务那份配置给了也不用（它随部署照线上重写）。"""

    def test_the_production_file_is_never_used(self):
        import os
        from unittest import mock

        sys.path.insert(0, str(ROOT / "scripts/acceptance"))
        import maclab_model

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "keys"
            with mock.patch.dict(os.environ, {maclab_model.KEY_FILE_ENV: ""}), self.assertRaises(SystemExit):
                maclab_model.read_key()
            with mock.patch.dict(os.environ, {maclab_model.KEY_FILE_ENV: str(path)}):
                path.write_text("PEARNLY_ANTHROPIC_API_KEY=sk-ant-test\n")
                self.assertEqual(maclab_model.read_key(), "sk-ant-test")
                path.write_text("PEARNLY_CLAUDE_OCR_URL=https://x\nPEARNLY_ANTHROPIC_API_KEY=sk-ant-test\n")
                with self.assertRaises(SystemExit):
                    maclab_model.read_key()


if __name__ == "__main__":
    unittest.main()
