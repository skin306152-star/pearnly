#!/usr/bin/env python3
"""假的识别模型（只用标准库，不联网、不花钱）：不是改识别的测试用它，不调真识别（用户 2026-12-22）。

顶替 Anthropic 的 ``/v1/messages``：识别请求回你整理好的读法，其余请求原样转给 ``--upstream``（实验栈的假智能体）。渲染、自检、转正、
复核、写账、代录全走真代码，只有「模型看图」这一步是假的。

    python3 scripts/scenarios/ocr_stub.py --readings <目录> [--port 18790] [--upstream http://agents:18780]
    bash scripts/scenarios/ocr_stub.sh on|off <栈名> <网页端口> [读法目录]      # 接到本机实验栈

读法目录里放 ``01-xxx.json``、``02-xxx.json``……：新来的一份文件按文件名次序领下一个，同一份重读（升级、单页重读）回同一个；格式照
``ocr-readings/01-credit-30-days.json``（虚构票，没印的填 null，金额写字符串，日期写公历）。真实客户票的读法只留本机，不进仓库。

限制：一份文件最多 8 页（更长的会分段，后面几段会被当成新文件）；改了 json 要重启。"""
import argparse
import base64
import copy
import hashlib
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RECOGNITION = {"documents", "printed_subtotal", "entries", "is_id_card"}  # 各种识别的输出结构里至少有一个，据此认出识别请求
SKIP_HEADERS = ("host", "content-length", "accept-encoding")


class Readings:
    """目录里的读法与「哪一页属于哪一份」：线程安全。"""

    def __init__(self, folder):
        self.files = sorted(Path(folder).glob("*.json"))
        self.used, self.pages, self.lock = 0, {}, threading.Lock()

    def pick(self, images):
        """这次请求的页 → (文件名, 只含这几页的读法)；没有可领的回 None。"""
        shas = [hashlib.sha256(image).hexdigest() for image in images]
        with self.lock:
            if not shas or shas[0] not in self.pages:
                if self.used >= len(self.files):
                    return None
                path, self.used = self.files[self.used], self.used + 1
                self.pages.update({sha: (path, number) for number, sha in enumerate(shas, 1)})
                first = 1
            else:
                path, first = self.pages[shas[0]]
        read = copy.deepcopy(json.loads(path.read_text(encoding="utf-8")))
        if shas and "documents" in read:
            read["documents"] = [dict(d, page=d["page"] - first + 1) for d in read["documents"]
                                 if first <= d["page"] < first + len(shas)]
        return path.name, read


def blank(value):
    """没印的字段：真模型回空串，读法里写 null。"""
    if isinstance(value, dict):
        return {key: blank(item) for key, item in value.items()}
    if isinstance(value, list):
        return [blank(item) for item in value]
    return "" if value is None else value


def stream(model, read):
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    events = [
        ("message_start", {"message": {"id": "msg_stub", "type": "message", "role": "assistant", "model": model, "content": [],
                                       "stop_reason": None, "stop_sequence": None, "usage": usage}}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": json.dumps(blank(read), ensure_ascii=False)}}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 0}}),
        ("message_stop", {}),
    ]
    return "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data}, ensure_ascii=False)}\n\n" for name, data in events).encode()


def handler(readings, upstream=""):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def out(self, status, body, kind="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def refuse(self, status, kind, message):
            self.out(status, json.dumps({"type": "error", "error": {"type": kind, "message": message}}).encode())

        def forward(self, data):
            if not upstream:
                return self.refuse(404, "not_found_error", "ocr stub: only recognition is answered here")
            headers = {key: value for key, value in self.headers.items() if key.lower() not in SKIP_HEADERS}
            request = urllib.request.Request(upstream + self.path, data=data, method=self.command, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    self.send_response(response.status)
                    self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    while chunk := response.read1(65536):
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except urllib.error.HTTPError as error:
                self.out(error.code, error.read())

        def do_GET(self):
            self.forward(None)

        def do_DELETE(self):
            self.forward(None)

        def do_POST(self):
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                body = json.loads(data)
            except ValueError:
                body = {}
            schema = ((body.get("output_config") or {}).get("format") or {}).get("schema") or {}
            fields = set(schema.get("properties") or {})
            if self.path.split("?")[0] != "/v1/messages" or not RECOGNITION & fields:
                return self.forward(data)
            if "printed_subtotal" in fields:  # 明细补读：没有要补的
                name, read = "明细补读", {"lines": [], "printed_subtotal": ""}
            else:
                blocks = [block for message in body["messages"] if isinstance(message["content"], list) for block in message["content"]]
                found = readings.pick([base64.b64decode(b["source"]["data"]) for b in blocks if b.get("type") == "image"])
                if found is None:
                    print("没有可用的读法了：在读法目录里再放一个 json 并重启", file=sys.stderr, flush=True)
                    return self.refuse(400, "invalid_request_error", "ocr stub: no reading left")
                name, read = found
            print("识别", body.get("model"), "→", name, flush=True)
            self.out(200, stream(body.get("model"), read), "text/event-stream")

    return Handler


def main():
    parser = argparse.ArgumentParser(description="假的识别模型：回整理好的读法，不调真识别")
    parser.add_argument("--readings", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18790)
    parser.add_argument("--upstream", default="")
    args = parser.parse_args()
    readings = Readings(args.readings)
    if not readings.files:
        raise SystemExit(f"{args.readings} 里没有读法（*.json）")
    print("就绪", len(readings.files), "份读法，端口", args.port, flush=True)
    ThreadingHTTPServer(("0.0.0.0", args.port), handler(readings, args.upstream)).serve_forever()


if __name__ == "__main__":
    main()
