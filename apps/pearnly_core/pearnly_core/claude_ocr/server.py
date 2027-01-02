"""甲骨文上的 claude-ocr 服务（ADR-022）：POST /v1/read，读一份单据（Haiku→Opus），只调 Anthropic；单据可以随请求带图，
也可以只给存在这台上的原件地址（``original``：对象名 + sha256），由这里读文件、转正、渲染。
只放行生产 IP（安全列表 + iptables）、HTTPS（自签证书，生产钉死指纹）、令牌校验。常驻、与 Anthropic 保持长连接。
环境变量：CLAUDE_OCR_TOKEN、ANTHROPIC_API_KEY、CLAUDE_OCR_CERT / CLAUDE_OCR_KEY、CLAUDE_OCR_PORT（默认 8443）、ORIGINALS_ROOT。
可选的测试通道：CLAUDE_OCR_TEST_TOKEN、ANTHROPIC_TEST_API_KEY 两个都配、且都与线上那份不同才开；带测试令牌的识别用测试密钥，
花费与线上分开。配置不全就关着，线上照常。
"""
import base64
import hashlib
import hmac
import json
import os
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pearnly_core.claude_ocr import engine, pages
from pearnly_core.claude_ocr.held import ID, Held

MAX_BODY = 60 * 1024 * 1024
MEDIA = {"image/jpeg", "image/png", "image/webp", "image/gif"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    client = None
    test_client = None  # 测试通道（``open_test_lane``）：没开时两个都空，只认线上令牌
    test_token = ""
    lane = ""  # 这次请求走哪条通道：live / test，每次请求验令牌时定
    held = Held()

    def log_message(self, fmt, *args):  # 不记录请求内容；只记方法、路径、状态
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body):
        if status != 200:
            self.close_connection = True  # 请求正文可能没读完：断开，别把残留当成下一个请求
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"ok": True, "held": True}) if self.path == "/healthz" else self._send(404, {"error": "not_found"})

    def authorized(self):
        """验令牌并定下通道（识别与原件接口共用这一处）。两个令牌每次都比完再判断，不让耗时透露对上了哪一个。
        线上令牌为空（配置坏了）时一律拒绝：空对空也算相等，不能当成对上了。"""
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").encode()
        token = os.environ.get("CLAUDE_OCR_TOKEN", "")
        live = hmac.compare_digest(given, token.encode()) and bool(token.strip())
        test = hmac.compare_digest(given, self.test_token.encode())
        self.lane = "live" if live else "test" if test and self.test_client is not None else ""
        return bool(self.lane)

    def do_POST(self):
        if not self.authorized():
            return self._send(403, {"error": "forbidden"})
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self._send(413, {"error": "too_large"})
        try:
            raw = self.rfile.read(length)
            body = json.loads(raw)
        except ValueError:
            return self._send(400, {"error": "bad_json"})
        if self.path == "/v1/read":
            return self.read(body, raw)
        answer = self.route(self.path, body)
        return self._send(*answer) if answer else self._send(404, {"error": "not_found"})

    def route(self, path, body):
        """别的内部接口（同一服务里的原件存取，见 ``infrastructure/claude-ocr/serve.py``）：回 ``(状态, 正文)``，不认识回 ``None``。"""
        return None

    def read(self, body, raw=b""):
        """带编号的同一份请求只读一次（``held``）：站点等不及再来要时接着等、或直接给读完的结果。"""
        started, request = time.monotonic(), body.get("request") if isinstance(body, dict) else None
        if isinstance(request, str) and ID.fullmatch(request):
            answer = self.held.run((self.lane, request, hashlib.sha256(raw).hexdigest()), lambda: self.answer(body))
        else:
            answer = self.answer(body)
        self.log_message("read %s in %.0fs lane=%s", answer[0], time.monotonic() - started, self.lane)  # 只记耗时与通道，不记内容
        self._send(*answer)

    def answer(self, body):
        """读一份 → ``(状态, 正文)``。"""
        try:
            text = body.get("text") or None
            if body.get("original") or body.get("originals"):
                found = (stored_pages(body["original"], body.get("page_range")) if body.get("original")
                         else stored_set(body["originals"], orient=bool(body.get("orient")), page_range=body.get("page_range")))
                if found is None:
                    return 404, {"error": "original_missing"}
                images, total, page_range = found
            else:
                images = [(i["media_type"], base64.b64decode(i["data"])) for i in body.get("images") or []]
                if not (images or isinstance(text, str)) or any(m not in MEDIA for m, _ in images):
                    return 400, {"error": "bad_images"}
                total = len(images)
                page_range = [1, min(total, engine.PAGES_PER_CALL)]
            hint = body.get("hint") or ""
            if not isinstance(hint, str) or len(hint) > 2000:
                raise ValueError("bad hint")
            client = self.test_client if self.lane == "test" else self.client
            result = engine.run(client, body["kind"], images, body.get("own_tax"), text, hint=hint, strong=bool(body.get("strong")),
                                deadline=time.monotonic() + engine.LIMIT_SECONDS)
        except (KeyError, ValueError) as error:
            return 400, {"error": type(error).__name__}
        except Exception as error:  # noqa: BLE001  Anthropic 出错：交给生产按工作单重试
            return 502, {"error": type(error).__name__, "detail": str(error)[:300]}
        # 一共几页、这次读的是哪几页：站点据此按段读完长文件（``segments``），并核对这台认得页范围
        return 200, result | {"page_total": total, "page_range": page_range}


# 存在这台上的原件（原件层，``pearnly_core.originals``）：``<站点>/originals/<原件名><扩展名>``，原件目录由 ORIGINALS_ROOT 给。
def original_path(name):
    """对象名 → 磁盘路径；形状不对（越出原件目录）抛 ``ValueError``（与原件层同一份校验）。"""
    from pearnly_core.originals import links

    root = os.environ.get("ORIGINALS_ROOT", "")
    if not root or not links.valid_object(name):
        raise ValueError("bad original name")
    return os.path.join(root, name)


def _stored(original):
    """原件地址 → ``(字节, 类型)``；不在了回 ``None``，内容不对抛 ``ValueError``。"""
    path = original_path(original.get("object"))
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except FileNotFoundError:
        return None
    if hashlib.sha256(data).hexdigest() != original.get("sha256"):
        raise ValueError("original checksum mismatch")
    media_type = pages.media_type_of(path)
    if not media_type:
        raise ValueError("unsupported original")
    return data, media_type


def _range(page_range, total):
    """站点要读的页范围 ``[首页, 末页]`` → 校验过的 ``(首页, 末页)``；不给时读第一段（同原来一次读整份：前几页）。"""
    if page_range is None:
        return 1, min(total, engine.PAGES_PER_CALL)
    if (not isinstance(page_range, list) or len(page_range) != 2 or any(type(n) is not int for n in page_range)
            or not 1 <= page_range[0] <= page_range[1] <= total or page_range[1] - page_range[0] >= engine.PAGES_PER_CALL):
        raise ValueError("bad page range")
    return tuple(page_range)


def stored_set(originals, orient=False, page_range=None):
    """一张单据的几份原件（ERP 一次带几个附件）按次序读；``orient``：每份先转正再出页（同 ERP 在生产上先转正再交识别）。
    几份按次序接起来算页，只出 ``page_range`` 这几页 → ``(页, 一共几页, [首页, 末页])``；有一份不在了回 ``None``。"""
    if not isinstance(originals, list) or not 1 <= len(originals) <= 20:
        raise ValueError("bad originals")
    files = []
    for original in originals:
        found = _stored(original)
        if found is None:
            return None
        files.append(pages.upright(*found) if orient else found)
    total = pages.total(files)
    first, last = _range(page_range, total)
    return pages.prepare(files, first=first, last=last), total, [first, last]


def stored_pages(original, page_range=None):
    """按原件地址读：读文件、核对 sha256、转正渲染成交给 Claude 的页 → ``(页, 一共几页, [首页, 末页])``；不在了回 ``None``，
    内容不对抛 ``ValueError``。带 ``page``（对账文档逐页读）时只出这一页，做法同生产逐页渲染（``pages.frame``）；
    否则只出 ``page_range`` 这几页（长文件按段读）。"""
    found = _stored(original)
    if found is None:
        return None
    if "page" in original:
        return pages.prepare([pages.frame(*found, original["page"])]), 1, [1, 1]
    total = pages.total([found])
    first, last = _range(page_range, total)
    return pages.prepare([found], first=first, last=last), total, [first, last]


def open_test_lane(handler, connect):
    """两个测试变量都配了、又都与线上那份不同，才开测试通道；否则关着并记一行原因（不带值），不影响线上。
    ``connect``：密钥 → Anthropic 客户端。"""
    handler.test_client, handler.test_token = None, ""
    token, key = (os.environ.get(name, "").strip() for name in ("CLAUDE_OCR_TEST_TOKEN", "ANTHROPIC_TEST_API_KEY"))
    if not token and not key:
        return
    live = os.environ.get("CLAUDE_OCR_TOKEN", "").strip()
    if not live:
        reason = "CLAUDE_OCR_TOKEN is empty"
    elif not token or not key:
        reason = "CLAUDE_OCR_TEST_TOKEN and ANTHROPIC_TEST_API_KEY must both be set"
    elif hmac.compare_digest(token.encode(), live.encode()):
        reason = "CLAUDE_OCR_TEST_TOKEN is the same as CLAUDE_OCR_TOKEN"
    elif hmac.compare_digest(key.encode(), os.environ["ANTHROPIC_API_KEY"].strip().encode()):
        reason = "ANTHROPIC_TEST_API_KEY is the same as ANTHROPIC_API_KEY"  # 开了也还是花线上的，日志却写 test
    else:
        handler.test_client, handler.test_token = connect(key), token
        return
    sys.stderr.write("warning: test lane is off: %s\n" % reason)


def main(handler=Handler):
    import anthropic

    def connect(key):
        return anthropic.Anthropic(api_key=key, max_retries=3, timeout=180)
    handler.client = connect(os.environ["ANTHROPIC_API_KEY"])
    open_test_lane(handler, connect)
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("CLAUDE_OCR_PORT", "8443"))), handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(os.environ["CLAUDE_OCR_CERT"], os.environ["CLAUDE_OCR_KEY"])
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
