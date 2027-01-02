"""甲骨文上的原件存储（ADR-023 / ADR-024，不依赖 Frappe）：选了 Claude 识别的租户，各产品的原件存这台、页数与预览在这台算。

两组接口，同一个存储目录（``ORIGINALS_ROOT``）：

- **对浏览器**（:class:`PublicHandler`，只听本机端口，经 Cloudflare 隧道接 ``originals.pearnly.com``，这台不对外开端口）：
  签名地址上传（PUT，同一对象只写一次，写过回 412）、下载（GET ``/o/``）、预览（GET ``/p/``，按需渲染并存下，下次直接给）。
  列表与网格的小图（GET ``/t/``，长边 480，第一次有人看时画好、存在预览目录里，随原件一起删）。
  签名由生产签（``links``），这里只验；生产不经手原件字节。
- **对生产**（:func:`route`，挂在 claude-ocr 服务的 8443 上：只放行生产 IP、钉死证书、带令牌）：上传后核对（同一份
  ``originals.checks.inspect``，不通过就删掉）、交字节来存（LINE、CC）、删除、取回字节（表格解析、导出打包）、列一个站的原件名
  （每月核对登记与原件）、盘用了多少。

盘快满时（:data:`PHOTO_FULL`、:data:`FULL`）先停收库存卡与物料图片、再停收全部；先看空间再写，不留半截文件。

渲染与核对同一时刻最多 ``WORK_SLOTS`` 份，多的稍等；这台 4 核 24G，压测前按这个保守值。
"""
import base64
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

from pearnly_core.originals import links
from pearnly_core.originals import checks
from pearnly_core.originals.rules import MAX_FILE_BYTES

PREVIEW_VERSION = "1"  # 画法变了就加一，旧图自然不再用
WORK_SLOTS = threading.BoundedSemaphore(int(os.environ.get("ORIGINALS_WORK_SLOTS", "3")))
CHUNK = 1024 * 1024
THUMB_VERSION = "1"  # 同上，小图的画法
# 盘用到百分之几：到 PHOTO_FULL 停收库存卡、物料图片（票据照收），到 FULL 全部停收。70% 由发版预检与每月核对报出来
PHOTO_FULL, FULL = 85, 95
LIST_PAGE = 5000


def root():
    value = os.environ.get("ORIGINALS_ROOT", "")
    if not value:
        raise RuntimeError("ORIGINALS_ROOT is not set")
    return value


def path_of(name):
    if not links.valid_object(name):
        raise ValueError("bad object name")
    return os.path.join(root(), name)


def _read(name):
    try:
        with open(path_of(name), "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def used_percent():
    usage = shutil.disk_usage(root())
    return usage.used * 100 / (usage.used + usage.free)


def room(photo=False):
    """还收不收：收回 ``None``；不收回原因（``storage_photo_full`` 只停图片、``storage_full`` 全停）。"""
    used = used_percent()
    if used >= FULL:
        return "storage_full"
    return "storage_photo_full" if photo and used >= PHOTO_FULL else None


def _create(target, content):
    """写一份新原件：先写临时文件再改名到位，已经有了回 ``False``；写不下（盘满）抛错，临时文件一定删掉。"""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temporary = target + f".{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(temporary, "wb") as handle:
            handle.write(content)
        os.link(temporary, target)  # 已经有了就失败：两个请求同时写同一对象，只有一个成功
        return True
    except FileExistsError:
        return False
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


# ── 对生产（内部接口）─────────────────────────────────────────────────────────────────────────────────────


def inspect(body, may_delete=True):
    """上传后核对：读出这份原件，过与服务器收原件同一份检查；不通过就删掉（页面才能用同一个键重传）。``may_delete`` 见 :func:`route`。"""
    name, filename = body.get("object"), body.get("filename")
    if not links.valid_object(name):
        return 400, {"status": "error", "code": "invalid_request"}
    with WORK_SLOTS:
        content = _read(name)
        if content is None:
            return 200, {"status": "rejected", "code": "original_missing"}
        try:
            meta = checks.inspect(filename, content)
        except (checks.Rejected, checks.OcrInputError) as error:
            if may_delete:
                _remove(name)
            return 200, {"status": "rejected", "code": error.code}
    return 200, {"status": "ok", "meta": meta, "md5": hashlib.md5(content).hexdigest()}


def _remove(name):
    try:
        os.remove(path_of(name))
    except FileNotFoundError:
        pass
    shutil.rmtree(os.path.join(root(), links.preview_prefix(name)), ignore_errors=True)


def delete(body):
    """删掉这些原件与它们的预览（删票后，``files.service.purge``）；已经不在的算删过。"""
    names = body.get("objects") or []
    if not isinstance(names, list) or not all(links.valid_object(name) for name in names):
        return 400, {"error": "invalid_request"}
    for name in names:
        _remove(name)
    return 200, {"deleted": len(names)}


def fetch(body):
    """取回原件字节（导出打包等少数要整份原件的地方）：核对 sha256 后 base64 返回。"""
    name, sha256 = body.get("object"), body.get("sha256")
    if not links.valid_object(name):
        return 400, {"error": "invalid_request"}
    content = _read(name)
    if content is None:
        return 404, {"error": "original_missing"}
    if hashlib.sha256(content).hexdigest() != sha256:
        return 409, {"error": "original_mismatch"}
    return 200, {"data": base64.b64encode(content).decode()}


def put(body, may_delete=True):
    """生产手上已有字节的原件（LINE 收单、CC 对话交来的文件）：直接交来存（同一对象只写一次；已有且内容相同算存过），
    存完照上传后同一份检查核对，不通过就删掉。"""
    name, filename = body.get("object"), body.get("filename")
    if not links.valid_object(name):
        return 400, {"status": "error", "code": "invalid_request"}
    try:
        content = base64.b64decode(body.get("data") or "", validate=True)
    except ValueError:
        return 400, {"status": "error", "code": "invalid_request"}
    if not content or len(content) > MAX_FILE_BYTES:
        return 200, {"status": "rejected", "code": "too_large" if content else "empty"}
    target = path_of(name)
    existing = _read(name)
    if existing is not None and existing != content:
        return 409, {"status": "error", "code": "original_conflict"}
    if existing is None:
        full = room(body.get("photo"))
        if full == "storage_photo_full":
            return 200, {"status": "rejected", "code": full}
        if full:
            return 507, {"error": full}  # 生产按「一时存不了」处理：页面稍后再试、队列重试
        _create(target, content)
    return inspect({"object": name, "filename": filename}, may_delete)


def listing(body):
    """一个站的原件名与大小，按名字一页 :data:`LIST_PAGE` 个：``{"objects": [[对象名, 字节数, 存入时刻]], "next": 下一页从哪里起}``。
    只回原件，不回预览。"""
    site, after = str(body.get("site") or ""), str(body.get("after") or "")
    if not links.valid_object(f"{site}/originals/ERO-{'0' * 48}.bin"):
        return 400, {"error": "invalid_request"}
    try:
        names = sorted(name for name in os.listdir(os.path.join(root(), site, "originals"))
                       if name > after and links.valid_object(f"{site}/originals/{name}"))
    except FileNotFoundError:
        names = []
    found = []
    for name in names[:LIST_PAGE]:
        try:
            stat = os.stat(os.path.join(root(), site, "originals", name))
        except FileNotFoundError:
            continue  # 列的时候正好被删掉
        found.append([f"{site}/originals/{name}", stat.st_size, int(stat.st_mtime)])
    return 200, {"objects": found, "next": names[LIST_PAGE - 1] if len(names) > LIST_PAGE else ""}


def space(_body):
    usage = shutil.disk_usage(root())
    return 200, {"used_percent": round(used_percent(), 1), "free_bytes": usage.free, "photo_full": PHOTO_FULL, "full": FULL}


ROUTES = {"/v1/originals/inspect": inspect, "/v1/originals/put": put, "/v1/originals/delete": delete,
          "/v1/originals/fetch": fetch, "/v1/originals/list": listing, "/v1/originals/space": space}


def route(path, body, may_delete=True):
    """``may_delete=False``（识别服务的测试通道）：什么都不删。测试站是线上站点的副本，站点名、对象名相同，原件又在同一个目录，
    副本的每日清理会删到线上还在用的那份。删除接口回拒绝；核对不通过的也留着，只回不通过。"""
    handler = ROUTES.get(path)
    if handler is None:
        return None
    if handler is delete and not may_delete:
        return 403, {"error": "delete_not_allowed"}
    return handler(body, may_delete) if handler in (inspect, put) else handler(body)


# ── 对浏览器（签名地址）────────────────────────────────────────────────────────────────────────────────────


def preview(name, sha256, kind, page):
    """一页预览图：存过就直接给，没有就画（与服务器、Cloud Run 同一份 ``render_page``）并存下。"""
    return _drawn(name, sha256, f"v{PREVIEW_VERSION}-{sha256[:16]}-p{int(page)}",
                  lambda content: checks.render_page(kind, content, int(page)))


def thumb(name, sha256):
    """列表、网格的小图：第一次有人看时画好存下，之后直接给。"""
    return _drawn(name, sha256, f"t{THUMB_VERSION}-{sha256[:16]}", checks.render_thumb)


def _drawn(name, sha256, filename, draw):
    folder = os.path.join(root(), links.preview_prefix(name))
    cached = os.path.join(folder, filename)
    try:
        with open(cached, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        pass
    with WORK_SLOTS:
        content = _read(name)
        if content is None or hashlib.sha256(content).hexdigest() != sha256:
            return None
        picture = draw(content)
    if room():
        return picture  # 盘满：照样给看，只是不存
    os.makedirs(folder, exist_ok=True)
    temporary = cached + f".{os.getpid()}.{threading.get_ident()}.tmp"
    with open(temporary, "wb") as handle:
        handle.write(picture)
    os.replace(temporary, cached)
    if not os.path.exists(path_of(name)):  # 画的时候原件正好被删了：刚存下的这张也删，不留没主的图
        shutil.rmtree(folder, ignore_errors=True)
    return picture


class PublicHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    signing_key = ""

    def log_message(self, fmt, *args):  # 只记方法与状态，不记签名与文件名
        sys.stderr.write("public %s\n" % (fmt % args).split("?")[0])

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "3600")

    def _reply(self, status, data=b"", content_type="text/plain; charset=utf-8", headers=()):
        if status >= 400:
            self.close_connection = True
        self.send_response(status)
        self._cors()
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _target(self):
        parts = urlsplit(self.path)
        kind, _sep, name = parts.path.lstrip("/").partition("/")
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        return kind, unquote(name), query

    def do_OPTIONS(self):
        self._reply(204)

    def do_GET(self):
        if self.path == "/healthz":
            return self._reply(200, b"ok")
        kind, name, q = self._target()
        if kind == "o" and links.verify(self.signing_key, "GET", name, q.get("e"), q.get("s"), q.get("h", ""),
                                             q.get("d", "")):
            content = _read(name)
            if content is None or hashlib.sha256(content).hexdigest() != q.get("h"):
                return self._reply(404, b"not found")
            return self._reply(200, content, "application/octet-stream",
                               [("Content-Disposition", "attachment; filename*=UTF-8''" + quote(q.get("d", ""), safe="")),
                                ("Cache-Control", "private, no-store")])
        if kind == "p" and str(q.get("n", "")).isdigit() and links.verify(
                self.signing_key, "PREVIEW", name, q.get("e"), q.get("s"), q.get("h", ""), q.get("k", ""), int(q["n"])):
            try:
                picture = preview(name, q.get("h", ""), q.get("k", ""), int(q["n"]))
            except checks.Rejected as error:
                return self._reply(422, error.code.encode())
            if picture is None:
                return self._reply(404, b"not found")
            return self._reply(200, picture, checks.preview_type(picture),
                               [("Cache-Control", "private, max-age=300"), ("Content-Disposition", "inline")])
        if kind == "t" and links.verify(self.signing_key, "THUMB", name, q.get("e"), q.get("s"), q.get("h", "")):
            try:
                picture = thumb(name, q.get("h", ""))
            except checks.Rejected as error:
                return self._reply(422, error.code.encode())
            if picture is None:
                return self._reply(404, b"not found")
            left = max(0, int(q["e"]) - int(time.time()))
            return self._reply(200, picture, checks.preview_type(picture),
                               [("Cache-Control", f"private, max-age={left}, immutable"), ("Content-Disposition", "inline")])
        return self._reply(403, b"forbidden")

    def _body(self, limit):
        """请求正文：认 Content-Length，也认分块传输（经隧道转过来时可能是分块的）。超过 ``limit`` 回 ``None``。"""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            data = bytearray()
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    self.rfile.readline()
                    return bytes(data)
                data += self.rfile.read(size)
                self.rfile.readline()
                if len(data) > limit:
                    return None
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if 0 <= length <= limit else None

    def do_PUT(self):
        kind, name, q = self._target()
        size = q.get("n", "")
        if kind != "o" or not size.isdigit() or not links.verify(self.signing_key, "PUT", name, q.get("e"),
                                                                       q.get("s"), int(size)):
            return self._reply(403, b"forbidden")
        target = path_of(name)
        if os.path.exists(target):
            return self._reply(412, b"exists")  # 同一对象只写一次：页面认 412 = 之前已经传上去了
        content = self._body(min(int(size), MAX_FILE_BYTES))
        if content is None or len(content) != int(size):
            return self._reply(400, b"size mismatch")
        full = room(q.get("c") == "photo")  # 正文收完才回：没收完就断开，浏览器只看到连接断了、看不到 507
        if full:
            return self._reply(507, full.encode())
        if not _create(target, content):
            return self._reply(412, b"exists")
        self._reply(200, json.dumps({"ok": True}).encode(), "application/json")


def public_server(port, signing_key, host="127.0.0.1"):
    PublicHandler.signing_key = signing_key
    return ThreadingHTTPServer((host, int(port)), PublicHandler)


__all__ = ["PublicHandler", "ROUTES", "delete", "fetch", "inspect", "listing", "preview", "public_server", "room", "route", "space", "thumb"]
