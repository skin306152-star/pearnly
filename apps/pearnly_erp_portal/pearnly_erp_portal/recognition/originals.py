"""采购 / 销售单据原件、库存单附件、盘点照片的上传（ADR-024 统一原件层）：网页上传附件不再走 Frappe 原生 ``upload_file`` 存本机，按租户路线存原件层
（选了 Claude → 甲骨文、谷歌租户 → 谷歌存储），本机只留登记 File（``pearnly_core.originals.registered``）；之后挂附件、识别、
预览、下载都照旧按 File 名。

- 直传：``begin`` 签一个上传地址，浏览器把原件直接 PUT 到存放处，``finish`` 请存放处读一遍（类型、页数、sha256）后登记。
- 经服务器（iPhone 照片要先转 JPEG、站点没配原件层）：``upload`` 收 multipart，交原件层存；没配原件层照旧建本机私有 File。
- 原件 id ``ERO-`` + 48 位十六进制，由「站点 + 本人 + 方向（采购 / 销售 / 入库 / 出库 / 盘点）+ 页面给的幂等键」算出：同一份重试不会存两份，别人猜不出。
"""
import hashlib
import re

import frappe
from frappe import _
from pearnly_core.originals import registered, store
from pearnly_core.originals.rules import IMAGE_EXTENSIONS, UPLOAD_MAX_BYTES, file_extension

from pearnly_erp_portal.access import guard

# 库存单附件（入库 / 出库）、盘点照片（主会话 10-26）同一套上传：按方向要各自的开单能力
CAPABILITY = {"purchase": "purchase.write", "sales": "sales.write", "stock_in": "stock.in", "stock_out": "stock.out",
              "stock_transfer": "stock.transfer", "stock_adjust": "stock.adjust",
              "stock_count": "count.write", "product": ("products.manage", "products.create", "count.write")}
KINDS = {**{suffix: "image" for suffix in IMAGE_EXTENSIONS}, ".pdf": "pdf"}
MAX_BYTES = UPLOAD_MAX_BYTES  # 共用层同一个数（页面上传框经启动信息 `pearnly_upload_max_bytes` 读它；12-03 由 20MB 放宽）
# 库存卡、物料图片超过这么大就是页面没压过（压好的长边 1024 JPEG 远不到），改走服务器压
PHOTO_DIRECT_BYTES = 1024 * 1024
KEY = re.compile(r"[A-Za-z0-9-]{8,64}")
HEIC = (".heic", ".heif")


def _original_id(direction, request_key):
    if direction not in CAPABILITY:
        frappe.throw(_("Invalid value"))
    needed = CAPABILITY[direction]
    if isinstance(needed, str):
        guard.require(needed)
    elif not any(guard.has(capability) for capability in needed):  # 物料图片：能改物料的、单据里和盘点时就地新建的都行
        guard.require(needed[0])
    if not isinstance(request_key, str) or not KEY.fullmatch(request_key):
        frappe.throw(_("Invalid value"))
    seed = f"{frappe.local.site}|{frappe.session.user}|{direction}|{request_key}"
    return "ERO-" + hashlib.sha256(seed.encode()).hexdigest()[:48]


def original_id(direction, request_key):
    """公开入口（同 :func:`_original_id`）：库存单附件不经网页上传、由 CC 引导把对话里的文件存成登记 File 时用同一种原件 id 写法
    （`inventory.stock_guide._stored_files`）；同样按方向要开单能力、幂等键同样的写法。"""
    return _original_id(direction, request_key)


def _reply(file):
    return {"name": file.name, "file_url": file.file_url, "file_name": registered.filename(file)}


def _existing(original_id):
    """这个键已经登记过（页面重试）：本人的那条登记。"""
    name = frappe.db.get_value("File", {"file_name": original_id + ".bin", "owner": frappe.session.user}, "name")
    return frappe.get_doc("File", name) if name else None


def _size(byte_size):
    try:
        size = int(byte_size)
    except (TypeError, ValueError):
        frappe.throw(_("Invalid value"))
    if not 0 < size <= MAX_BYTES:
        frappe.throw(_("This document is too large"))
    return size


def begin(direction, filename, byte_size, request_key, photo=False):
    """直传第一步：``{"direct": 1, "url", "headers"}``；已登记过回 ``{"direct": 1, "done"}``；不直传（iPhone 照片、站点没配
    原件层）回 ``{"direct": 0}``，页面改用 :func:`upload`。``photo``：库存卡、物料图片，只有页面压成小 JPEG 的才直传。"""
    original_id, size = _original_id(direction, request_key), _size(byte_size)
    suffix = file_extension(filename)
    if suffix not in KINDS or photo and (suffix not in (".jpg", ".jpeg") or size > PHOTO_DIRECT_BYTES):
        return {"direct": 0}
    existing = _existing(original_id)
    if existing:
        return {"direct": 1, "done": _reply(existing)}
    return store.begin_upload(original_id, suffix, size, **({"photo": True} if photo else {}))


def finish(direction, filename, byte_size, request_key):
    """直传第二步：存放处读一遍、核对与声明的一致后登记。存放处一时忙 / 连不上回 ``{"retry": 秒}``（页面过几秒再来）。"""
    from pearnly_core.execution.errors import Deferred

    original_id, size = _original_id(direction, request_key), _size(byte_size)
    suffix = file_extension(filename)
    existing = _existing(original_id)
    if existing:
        return _reply(existing)
    if suffix not in KINDS or store.where() == store.LOCAL:
        frappe.throw(_("Invalid file"))
    try:
        result = store.finish_upload(original_id, suffix, filename)
    except Deferred as error:
        return {"retry": max(1, int(error.delay or 5))}
    if result["status"] != "ok":
        _refused(result.get("code"))
    meta = result["meta"]
    if (meta.get("filename"), meta.get("suffix"), meta.get("byte_size"), meta.get("kind")) != (
            filename, suffix, size, KINDS[suffix]):
        store.delete([result["ref"]])  # 传上去的与声明的不一样：不登记，删掉（同一个键才能重传）
        frappe.throw(_("Invalid file"))
    return _reply(registered.create(original_id, filename, result))


def upload(direction, request_key, photo=False):
    """经服务器上传一份（multipart 字段 ``file``）：交原件层存（iPhone 照片先转 JPEG；``photo`` 一律压成同一规格）；站点没配原件层照旧
    建本机私有 File。"""
    from pearnly_core.execution.errors import Deferred

    original_id = _original_id(direction, request_key)
    sent = (frappe.request.files or {}).get("file") if frappe.request else None
    if sent is None:
        frappe.throw(_("File not found"))
    filename, content = sent.filename or "document", sent.stream.read(MAX_BYTES + 1)
    _size(len(content))
    if file_extension(filename) not in KINDS and not filename.lower().endswith(HEIC):
        frappe.throw(_("Only an image or a PDF can be recognised"))
    existing = _existing(original_id)
    if existing:
        return _reply(existing)
    if photo:
        from pearnly_core.desk.upload import item_photo

        content, filename = item_photo(content, filename)
    try:
        stored = registered.put(original_id, filename, content, **({"photo": True} if photo else {}))
    except Deferred:
        frappe.throw(_("The file could not be saved. Please try again shortly."))
    if stored is None:  # 这个站点没配原件层：原件层会把读不出的图退回来，这里同样当场退
        if KINDS.get(file_extension(filename)) == "image" and not _readable(content):
            _refused("image_unreadable")
        local = frappe.get_doc({"doctype": "File", "file_name": filename, "is_private": 1, "content": content})
        return _reply(local.insert(ignore_permissions=True))
    if isinstance(stored, dict):
        _refused(stored.get("code"))
    return _reply(stored)


def _refused(code):
    """原件层不收的：坏图说清楚是图读不出、怎么办，别的照旧。"""
    from pearnly_core.desk import heic

    if code == "image_unreadable":
        heic.unreadable()
    if code == "storage_photo_full":
        frappe.throw(_("original.storageFull"))
    frappe.throw(_("Invalid file"))


def _readable(content):
    """图片读得出来吗（iPhone 照片按转成 JPEG 之后算，存盘时会转；TIFF 也收，识别要用）。"""
    from pearnly_core.desk import heic

    return bool(heic.to_jpeg(content) if heic.is_heic(content) else heic.picture_kind(content))  # iPhone 照片转不了抛出「无法读取此照片」


# ── 识别时读原件 ─────────────────────────────────────────────────────────────


def claude_originals(files):
    """选了 Claude、要读的几份都在甲骨文：交识别带的 ``[(对象名, sha256)]``（甲骨文自己读、转正、渲染，不经过这台）；
    否则 ``None``（照旧取回字节在这台转正）。"""
    from pearnly_core.claude_ocr import client

    if not files or not client.uses_claude():
        return None
    refs = [registered.stored(file) for file in files]
    return refs if all(ref and len(ref) == 2 for ref in refs) else None


def _pages(content, mime):
    """一份附件 → 交识别的几张图：多页 TIFF 一帧一张（页数、计费、转正都按张走，上限同 PDF）；其余原样一份。"""
    from pearnly_core.originals import frames

    from pearnly_erp_portal.recognition import inputs

    try:
        total = 1 if mime == "application/pdf" else frames.count(content)
    except ValueError:
        frappe.throw(_("Invalid file"))
    if total > inputs.MAX_PAGES:
        frappe.throw(_("This PDF has more than {0} pages").format(inputs.MAX_PAGES))
    return [(content, mime)] if total == 1 else [(frames.single(content, number), "image/png")
                                                 for number in range(1, total + 1)]


def contents(chosen):
    """``[(File, 类型)]`` → 识别要的 ``[(字节, 类型)]`` 与各份字节的 sha256（原件在原件层的从那边取回；存本机的旧 iPhone 照片读之前
    转成 JPEG，``pearnly_core.desk.heic``）。"""
    from pearnly_core.desk import heic

    images, hashes = [], []
    for file, mime in chosen:
        content = registered.content(file)
        if heic.is_heic(content):
            content, mime = heic.to_jpeg(content), "image/jpeg"
        images += _pages(content, mime)
        hashes.append(hashlib.sha256(content).hexdigest())
    return images, hashes
