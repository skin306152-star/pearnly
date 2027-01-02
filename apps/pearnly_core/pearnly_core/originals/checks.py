"""原件检查（纯：不依赖 Frappe、无 IO）：文件名、类型、大小、PDF 能否打开 / 是否加密 / 页数、图片能否解码。

服务器收原件（``files.service.inspect_content``）和 Cloud Run 核对浏览器直传的原件（ADR-016）用同一份检查，
不合格时给出同一个错误代码，服务器再换成原来的提示文字。
"""
import hashlib
import io
from pathlib import PurePath

from pearnly_core.originals.rules import (IMAGE_EXTENSIONS, MAX_FILE_BYTES, MAX_PDF_PAGES, TABLE_EXTENSIONS,
    OcrInputError, validate_input_metadata)

# 错误代码 → 服务器上的提示文字（``files.service.MESSAGES``）；``OcrInputError`` 的代码原样带出。
CODES = ("invalid_filename", "unsupported_type", "empty", "too_large", "pdf_password", "pdf_unreadable",
         "pdf_pages", "image_unreadable", "preview_too_large", "preview_unsupported")
MAX_PREVIEW_PIXELS = 16_000_000
# 预览图超过这个大小（照片、扫描件）改用 JPEG（质量 85）：同样清楚，体积约十分之一，省出网流量（ADR-016）；
# 文字页的 PNG 本来就小，照旧 PNG。只影响页面上的预览，不影响识别。
PREVIEW_PNG_LIMIT = 400 * 1024
# 小图：列表、网格、收银台的格子用（2027-01-02）。长边 480、WebP 80，一张约 17KB，是大图的十分之一
THUMB_EDGE, THUMB_QUALITY = 480, 80


class Rejected(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def filename_of(filename):
    """去掉路径，只留文件名；不合规就 ``Rejected("invalid_filename")``。"""
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not name or len(name) > 255 or any(c in name for c in ("\x00", "\r", "\n")):
        raise Rejected("invalid_filename")
    return name


def suffix_of(filename):
    suffix = PurePath(filename).suffix.lower()
    if suffix not in IMAGE_EXTENSIONS | TABLE_EXTENSIONS | {".pdf"}:
        raise Rejected("unsupported_type")
    return suffix


def inspect(filename, content):
    """返回 ``{filename, suffix, kind, page_count, byte_size, sha256}``；不合格抛 ``Rejected`` 或 ``OcrInputError``。
    ``content`` 是 bytes 或磁盘上的一份（`local_file.LocalFile`，按路径打开、摘要按块算，不整份进内存）。"""
    import pymupdf
    from PIL import Image

    from pearnly_core.originals import frames, local_file

    filename = filename_of(filename)
    suffix = suffix_of(filename)
    on_disk = local_file.is_local(content)
    if not (on_disk or isinstance(content, bytes)) or not content:
        raise Rejected("empty")
    if len(content) > MAX_FILE_BYTES:
        raise Rejected("too_large")
    count = 1
    kind = "document"
    if suffix == ".pdf":
        kind = "pdf"
        try:
            opened = pymupdf.open(content.path, filetype="pdf") if on_disk else pymupdf.open(stream=content, filetype="pdf")
            with opened as document:
                if document.needs_pass:
                    raise Rejected("pdf_password")
                count = len(document)
        except (ValueError, RuntimeError, pymupdf.FileDataError) as exc:
            if isinstance(exc, Rejected):
                raise
            raise Rejected("pdf_unreadable") from exc
        if not 1 <= count <= MAX_PDF_PAGES:
            raise Rejected("pdf_pages")
    elif suffix in IMAGE_EXTENSIONS:
        kind = "image"
        try:
            with Image.open(content.path if on_disk else io.BytesIO(content)) as image:
                image.verify()
            count = frames.count(content)  # 扫描仪的多页 TIFF 按帧算页，与 PDF 同一个上限
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise Rejected("image_unreadable") from exc
        if count > MAX_PDF_PAGES:
            raise Rejected("pdf_pages")
    validate_input_metadata(filename, len(content), pdf_page_count=count if kind == "pdf" else None,
                            image_page_count=count if kind == "image" else 1)
    return {"filename": filename, "suffix": suffix, "kind": kind, "page_count": count,
            "byte_size": len(content), "sha256": local_file.digest(content) if on_disk else hashlib.sha256(content).hexdigest()}


def render_thumb(data):
    """一张图片的小图（WebP，按 EXIF 转正，只缩不放大；多页 TIFF 取第一页）。不是读得出的图片抛 ``Rejected``。"""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as image:
            image.draft("RGB", (THUMB_EDGE, THUMB_EDGE))  # JPEG 直接按缩小后的尺寸解码，别的格式不理
            if image.width * image.height > MAX_PREVIEW_PIXELS:
                raise Rejected("preview_too_large")
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA", "P"):  # 透明的地方铺白底，不变黑
                image = image.convert("RGBA")
                image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
            image = image.convert("RGB")
            image.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="WEBP", quality=THUMB_QUALITY)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        if isinstance(exc, Rejected):
            raise
        raise Rejected("preview_unsupported") from exc


def sheet_picture(data):
    """同上的小图，给 Excel 用的 JPEG：旧版 Excel 不一定显示 WebP。``data`` 是原件，或 :func:`render_thumb` 画好的那张。"""
    from PIL import Image

    small = data if preview_type(data[:12]) == "image/webp" else render_thumb(data)
    output = io.BytesIO()
    with Image.open(io.BytesIO(small)) as image:
        image.convert("RGB").save(output, format="JPEG", quality=THUMB_QUALITY)
    return output.getvalue()


def preview_type(picture):
    if picture[:4] == b"RIFF" and picture[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg" if picture[:3] == b"\xff\xd8\xff" else "image/png"


def render_page(kind, data, number):
    """原件一页的预览图（PDF 150 dpi；照片按原比例长边不超过 2048）：PNG，超过 ``PREVIEW_PNG_LIMIT`` 时 JPEG。
    服务器与 Cloud Run 同一份（ADR-016）。"""
    import pymupdf
    from PIL import Image, ImageOps

    if kind == "pdf":
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            selected = pdf[number - 1]
            scale = 150 / 72
            if selected.rect.width * selected.rect.height * scale * scale > MAX_PREVIEW_PIXELS:
                raise Rejected("preview_too_large")
            pixmap = selected.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            picture = pixmap.tobytes("png")
            return picture if len(picture) <= PREVIEW_PNG_LIMIT else pixmap.tobytes("jpg", jpg_quality=85)
    if kind == "image":
        from pearnly_core.originals import frames

        try:
            data = frames.single(data, number)  # 多页 TIFF 的这一页；其余图片只有第 1 页、原样
        except ValueError as exc:
            raise Rejected("preview_unsupported") from exc
        with Image.open(io.BytesIO(data)) as image:
            if image.format in ("JPEG", "MPO"):
                # 手机照片（iPhone 2400 万 / 4800 万像素）：JPEG 按 1/2–1/8 直接缩小解码，内存跟着缩小后的尺寸走，
                # 预览本来就只要 2048 边长（2026-09-30 测试站点 IMG_3134.JPG 5712×4284 原来被拒，页面显示无法加载预览）。
                # 按原图比例要（长边 2048）：要正方形的话横拍照片短边不够缩一半，照样按原尺寸解码。
                longest = max(image.width, image.height)
                image.draft("RGB", (max(1, image.width * 2048 // longest), max(1, image.height * 2048 // longest)))
            if image.width * image.height > MAX_PREVIEW_PIXELS:
                raise Rejected("preview_too_large")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((2048, 2048))
            output = io.BytesIO()
            image.save(output, format="PNG")
            if output.tell() <= PREVIEW_PNG_LIMIT:
                return output.getvalue()
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=85)
            return output.getvalue()
    raise Rejected("preview_unsupported")


__all__ = ["CODES", "OcrInputError", "Rejected", "filename_of", "inspect", "render_page", "render_thumb", "sheet_picture", "suffix_of"]
