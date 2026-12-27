"""iPhone 照片（HEIC / HEIF）在收文件那一步转成 JPEG，再进原有流程（2026-10-02，压测窗口转用户口径：「iPhone 默认就是 HEIC，
客户把照片传到电脑再上传就会被拒，这是真实场景」）。

三个产品统一处理：走 Frappe 原生上传的（ERP 附件、DMS、Cowork 工作附件……）由 ``File`` 的扩展类在存盘之前
（`originals.registered.RegisteredFile.before_insert` → :func:`convert_file`）转。不能挂 ``before_insert`` 文档事件：框架先跑类自己的
``before_insert``（里面已经存盘）再跑事件，那样只改得了名字、存下的还是 HEIC（D-156，10-02 起一直如此）。Cowork 原件自己的上传口在校验类型之前调 :func:`to_jpeg`。LINE 送来的照片 LINE 已经转成 JPEG，不经这里。
解码用 ``pi-heif``（pillow-heif 的只解码版，BSD-3；自带的 libheif / libde265 是 LGPL，不带编码器），版本钉在镜像里。
按文件头判断，不按扩展名：改了名的 HEIC 也认，扩展名写 .heic 的 JPEG 不动。
"""
import io

import frappe
from frappe import _

# ISO BMFF 的主品牌：HEIC / HEIF 静态图与图片序列（不含 AVIF，那是另一种编码）
BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})
EXTENSIONS = (".heic", ".heif")
# CC 对话附件也收 TIFF / BMP（12-03 用户批：识别限制不比引擎严）；对话模型只看 JPEG / PNG / GIF / WebP，收件时同样转 JPEG
# （多页 TIFF 转成 PDF、一帧一页，12-22；:func:`for_chat`）。按文件头认：TIFF「II*\0」/「MM\0*」，BMP「BM」且保留字段为 0。
RASTER_EXTENSIONS = (".tif", ".tiff", ".bmp")
QUALITY = 92
# 图片格里浏览器直接显示得了的（按内容认）；MPO 是部分手机拍的 JPEG
VIEWABLE = frozenset({"JPEG", "MPO", "PNG", "WEBP", "GIF", "BMP", "AVIF"})
VIEWABLE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"})


def is_heic(content) -> bool:
    return isinstance(content, (bytes, bytearray)) and len(content) > 12 and content[4:8] == b"ftyp" \
        and bytes(content[8:12]) in BRANDS


def is_raster(content) -> bool:
    """TIFF / BMP（对话模型不收，收件时转 JPEG）。"""
    head = bytes(content[:10]) if isinstance(content, (bytes, bytearray)) else b""
    # BMP 再核文件头的保留字段（第 6–9 字节为 0）：只看「BM」会把 BMW 开头的 CSV / 文本当成位图
    return head[:4] in (b"II*\x00", b"MM\x00*") or (len(head) == 10 and head[:2] == b"BM" and head[6:10] == b"\x00" * 4)


def needs_jpeg(content) -> bool:
    """收进 CC 对话前要转 JPEG 的（iPhone 照片、TIFF、BMP）：按文件头判断。"""
    return is_heic(content) or is_raster(content)


def _opener():
    from pi_heif import register_heif_opener

    register_heif_opener()


def to_jpeg(content: bytes) -> bytes:
    """HEIC / HEIF → JPEG（按照片里记的方向转正、去掉透明通道）。读不出（损坏、截断、不是 HEIC）报人话，不抛内部异常。"""
    from PIL import Image, ImageOps

    try:
        _opener()
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            picture = ImageOps.exif_transpose(image).convert("RGB")
        out = io.BytesIO()
        picture.save(out, "JPEG", quality=QUALITY)
        return out.getvalue()
    except Exception:
        unreadable()


def jpeg_name(filename: str) -> str:
    """``IMG_0001.HEIC`` / ``scan.tif`` → ``IMG_0001.jpg`` / ``scan.jpg``；别的扩展名保留、后面加上 ``.jpg``。"""
    name = filename or "photo"
    stem, dot, suffix = name.rpartition(".")
    if dot and ("." + suffix.lower()) in EXTENSIONS + RASTER_EXTENSIONS:
        name = stem
    return name + ".jpg"


# 按文件头认的几种图片 → (该用的扩展名, 算对的扩展名)。只管这四种：浏览器直接显示、文件头一眼认得准的
_HEADS = ((lambda head: head[:3] == b"\xff\xd8\xff", ".jpg", (".jpg", ".jpeg")),
          (lambda head: head[:8] == b"\x89PNG\r\n\x1a\n", ".png", (".png",)),
          (lambda head: head[:6] in (b"GIF87a", b"GIF89a"), ".gif", (".gif",)),
          (lambda head: head[:4] == b"RIFF" and head[8:12] == b"WEBP", ".webp", (".webp",)))


def true_name(filename: str, head) -> str:
    """名字写成一种图片、内容是另一种的，扩展名改成内容真是的那种（``capture_1.png`` 里是 JPEG → ``capture_1.jpg``），字节不动。
    框架上传器在手机上「拍照」交来的就是这样：相机给的是 JPEG，名字写死 ``.png``（D-185）；下载、打包都照登记的名字给扩展名，
    按扩展名认格式的软件会打不开。``head`` 给文件开头 12 字节以上。不是这四种图、名字不是图片扩展名的（PDF、表格、没有扩展名）
    原样返回；写 ``.heic`` 的 JPEG 照旧不动（见本文件开头）。"""
    stem, dot, suffix = (filename or "").rpartition(".")
    current = "." + suffix.lower()
    if not (dot and stem) or current not in VIEWABLE_EXTENSIONS and current not in RASTER_EXTENSIONS:
        return filename
    head = bytes(head[:12]) if isinstance(head, (bytes, bytearray)) else b""
    for matches, proper, accepted in _HEADS:
        if matches(head):
            return filename if current in accepted else stem + proper
    return filename


def for_chat(content: bytes, filename: str) -> tuple[bytes, str, str]:
    """:func:`needs_jpeg` 认出的文件 → 收进 CC 对话的 ``(字节, 文件名, 类型)``：多页 TIFF 转成 PDF（各页都在），其余转 JPEG。"""
    from pearnly_core.originals import frames
    from pearnly_core.originals.rules import MAX_PDF_PAGES

    try:
        pages = frames.count(content)
    except ValueError:
        frappe.throw(_("This photo could not be read. Save it as JPEG and upload it again."))
    if pages > MAX_PDF_PAGES:
        frappe.throw(_("This PDF has more than {0} pages").format(MAX_PDF_PAGES))
    name = jpeg_name(filename)
    if pages > 1:
        try:
            return frames.to_pdf(content), name[:-len("jpg")] + "pdf", "application/pdf"
        except Exception:
            frappe.throw(_("This photo could not be read. Save it as JPEG and upload it again."))
    return to_jpeg(content), name, "image/jpeg"


def picture_kind(content) -> str:
    """读得出的图片是哪种（PIL 的叫法），读不出回空串。两亿像素手机拍的超过 PIL 的防护线（约 1.79 亿），打开就抛；那时文件头已经
    读对了，按文件头认种类，不当成坏图。"""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(content)) as image:
            kind = image.format or ""
            image.verify()
        return kind
    except Image.DecompressionBombError:
        return "JPEG" if content[:3] == b"\xff\xd8\xff" else "TIFF" if is_raster(content) and content[:2] != b"BM" else "PNG"
    except Exception:  # noqa: BLE001 — 坏图、不是图：PIL 抛的类型不一
        return ""


def is_viewable(content) -> bool:
    """这份内容是不是读得出、浏览器也显示得了的图片。"""
    return picture_kind(content) in VIEWABLE


def viewable_file(name) -> bool:
    """要放进图片格的一条 File（物料图、盘点照片）显示得出来吗。原件层存的那边收的时候已经解过码，只看是哪种图；存本机的
    按内容认（SVG 是文字，照旧收）。"""
    from pearnly_core.originals import registered
    from pearnly_core.originals.rules import file_extension

    doc = frappe.get_doc("File", name)
    if registered.entry(doc):
        return file_extension(registered.filename(doc)) in VIEWABLE_EXTENSIONS
    try:
        return file_extension(doc.file_name) == ".svg" or is_viewable(registered.content(doc))
    except OSError:  # 记录还在、盘上那份没了
        return False


def unreadable() -> None:
    """真读不出的坏图：三个产品同一句。"""
    frappe.throw(_("This photo could not be read. Save it as JPEG and upload it again."))


def photo_bytes(content: bytes) -> bytes:
    """要放进图片格的字节：浏览器显示得了的原样；读得出、只是显示不了的（TIFF、HEIC）转 JPEG（多页的取第一页）；读不出回空。"""
    if is_viewable(content):
        return content
    return to_jpeg(content) if is_heic(content) or picture_kind(content) else b""


TURNED = "pearnly:photo-turned:"
TURNED_KEPT = 24 * 3600


def turned_into(url) -> str | None:
    """这个地址的图转过（`as_photo` 把原来那条删了）：回转成的那条 File。同一个请求重发时，按它认出已经存好了。"""
    name = frappe.cache.get_value(TURNED + str(url))
    return name if name and frappe.db.exists("File", name) else None


def as_photo(name) -> str | None:
    """要放进图片格的一条 File 回显示得出来的那条：本来就行的是它自己；TIFF 之类转成 JPEG 另存一条（原来那条没挂过别处就删掉）；
    真读不出回 ``None``。物料图、商品图、盘点照片（ERP、Cowork）都走这里，收哪些格式只在这一处定。"""
    from pearnly_core.originals import registered

    if viewable_file(name):
        return name
    from pearnly_core.execution.errors import Deferred

    doc = frappe.get_doc("File", name)
    try:
        content = registered.content(doc)
    except (Deferred, OSError):
        if registered.entry(doc):  # 存放处一时连不上（甲骨文抛 Deferred，谷歌存储的网络错是 OSError）：不是坏图，请人稍后再来
            frappe.throw(_("upload.deferred"))
        return None  # 存本机的，盘上那份没了
    picture = photo_bytes(content)
    if not picture:
        return None
    filename, stored = jpeg_name(registered.filename(doc)), None
    if registered.entry(doc):  # 原来存在原件层的，转好的也存原件层
        import uuid

        try:
            stored = registered.put(doc.file_name[:4] + (uuid.uuid4().hex + uuid.uuid4().hex)[:48], filename, picture)
        except Deferred:
            stored = None  # 存放处一时连不上：先存本机，照样看得到
    if stored is None or isinstance(stored, dict):
        stored = frappe.get_doc({"doctype": "File", "file_name": filename, "is_private": 1,
                                 "content": picture}).insert(ignore_permissions=True)
    # 转码、存放要一会儿，这期间可能被别的单挂走了：删之前加锁再看一眼
    now = frappe.db.get_value("File", name, ["owner", "attached_to_name"], as_dict=True, for_update=True)
    if now and now.owner == frappe.session.user and not now.attached_to_name:
        frappe.cache.set_value(TURNED + doc.file_url, stored.name, expires_in_sec=TURNED_KEPT)
        # overwrite-ok: 删不删由上一行加锁读的结果定；前面几处提前返回看的是图片内容，不是挂没挂
        frappe.delete_doc("File", doc.name, ignore_permissions=True, delete_permanently=True)
    return stored.name


def refuse_broken(doc):
    """存 .jpg 时框架报了错（`RegisteredFile.save_file`）：框架会先去 EXIF、转正，坏图、截断的图在那里抛 PIL 的错，页面上是「500 上传
    出错」。再做一遍同一步，还是打不开就换成那句「无法读取此照片」；打得开的不是图的问题，回到调用方照原样抛。
    只在报错之后看：正常存的一个字节都不碰（Cowork 原件自己有存法，EXIF 要原样留着）。"""
    import mimetypes

    from frappe.utils.image import strip_exif_data

    content = getattr(doc, "_content", None)
    if mimetypes.guess_type(doc.file_name or "")[0] != "image/jpeg" or not isinstance(content, (bytes, bytearray)):
        return
    try:
        strip_exif_data(bytes(content), "image/jpeg")
    except Exception:  # noqa: BLE001 — PIL 抛的类型不一
        frappe.clear_messages()  # 上传时先压缩过的，框架会留一句 PIL 的英文
        unreadable()


def convert_file(doc):
    """File 存盘之前：带内容上传的 HEIC 转成 JPEG 再存（文件名一并改成 .jpg）；名字写成另一种图片的改成内容真是的那种
    （:func:`true_name`）。只按网址登记、不带内容的不动。"""
    content = getattr(doc, "content", None)
    if not content:
        return
    if isinstance(content, str):
        if not getattr(doc, "decode", False):
            return  # 文本内容（不是上传的图片）
        import base64

        try:
            raw = base64.b64decode(content.split(",", 1)[-1])
        except Exception:
            return
    else:
        raw = bytes(content)
    if not is_heic(raw):
        doc.file_name = true_name(doc.file_name, raw)  # 只改名：字节、编码方式都不动
        return
    doc.content = to_jpeg(raw)
    doc.decode = False
    doc.file_name = jpeg_name(doc.file_name)
