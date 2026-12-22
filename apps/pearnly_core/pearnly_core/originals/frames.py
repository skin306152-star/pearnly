"""一份图片原件有几页（纯：不依赖 Frappe）：扫描仪输出的多页 TIFF 按帧算页，与 PDF 一样逐页识别、计费、预览（2026-12-22 H15）。

其余图片都是一页：GIF 多帧是动图，只看第一帧；TIFF 里标成「缩小版」「蒙版」的帧（相机、修图软件附带的缩略图）不是一页。
按文件头认 TIFF，不看扩展名。只有一页的原件一个字节都不动。
"""
import io

HEADS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")  # 后两种是 BigTIFF
SUBFILE, OLD_SUBFILE = 254, 255
SCAN_LIMIT = 2000  # 数到这里为止（页数上限是 `rules.MAX_PDF_PAGES`，早就超了）


def _open(content):
    from PIL import Image

    from pearnly_core.originals import local_file

    return Image.open(content.path if local_file.is_local(content) else io.BytesIO(content))


# 图像数据的位置与长度（条 / 块）
EXTENTS = ((273, 279), (324, 325))


def _end(tags):
    """这一帧的图像数据在文件里到哪为止。"""
    return max((start + size for starts, sizes in EXTENTS
                for start, size in zip(tags.get(starts) or (), tags.get(sizes) or ())), default=0)


def _pages(image, size=None):
    """这份 TIFF 里算页的那几帧（从 0 数）。``size``：文件多大——多页的某一帧超出文件（没传完整）抛 ``ValueError``。"""
    found, index, end = [], 0, 0
    while index < SCAN_LIMIT:
        try:
            image.seek(index)
        except EOFError:
            break
        tags = image.tag_v2
        if not int(tags.get(SUBFILE) or 0) & 0b101 and tags.get(OLD_SUBFILE) != 2:
            found.append(index)
            end = max(end, _end(tags))
        index += 1
    if size is not None and len(found) > 1 and end > size:
        raise ValueError("truncated")
    return found or [0]


def is_tiff(content) -> bool:
    from pearnly_core.originals import local_file

    return local_file.head(content, 4) in HEADS


def count(content) -> int:
    """图片原件一共几页（字节或磁盘上的一份）。后面的页读不开（文件没传完整、坏了）抛 ``ValueError``：不能当成少几页。"""
    if not is_tiff(content):
        return 1
    try:
        with _open(content) as image:
            return len(_pages(image, len(content)))
    except Exception as exc:  # noqa: BLE001 - 坏文件：PIL 抛的类型不一
        raise ValueError("unreadable image") from exc


def single(content, number=1):
    """第 ``number`` 页的图片字节：只有一页的原样返回；多页 TIFF 取出那一帧存成 PNG（不损失）。页号不对抛 ``ValueError``。"""
    total = count(content)
    if type(number) is not int or not 1 <= number <= total:
        raise ValueError("bad page")
    if total == 1:
        return content
    from PIL import ImageOps

    with _open(content) as image:
        image.seek(_pages(image)[number - 1])
        picture = ImageOps.exif_transpose(image)
        if picture.mode not in ("1", "L", "RGB"):
            picture = picture.convert("RGB")
        out = io.BytesIO()
        picture.save(out, "PNG", compress_level=1)
        return out.getvalue()


def to_pdf(content) -> bytes:
    """多页 TIFF → 每帧一页的 PDF（CC 对话附件：对话模型不收 TIFF）。一页一页放，不把整份解开在内存里。"""
    import pymupdf

    with pymupdf.open() as document:
        for number in range(1, count(content) + 1):
            data = single(content, number)
            shape = pymupdf.Pixmap(data)
            scale = 842 / max(shape.width, shape.height)  # 长边按 A4
            page = document.new_page(width=shape.width * scale, height=shape.height * scale)
            colored = shape.n > 1
            shape = None
            if colored:  # 彩色扫描存 JPEG，黑白灰度照旧无损
                from PIL import Image

                out = io.BytesIO()
                Image.open(io.BytesIO(data)).convert("RGB").save(out, "JPEG", quality=92)
                data = out.getvalue()
            page.insert_image(page.rect, stream=data)
        return document.tobytes(deflate=True)


__all__ = ["count", "is_tiff", "single", "to_pdf"]
