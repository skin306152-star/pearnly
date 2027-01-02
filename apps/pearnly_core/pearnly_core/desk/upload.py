"""上传前在浏览器里把照片缩到识别用得上的大小（所有租户都开，不按租户开关：用户 2026-10-07；
2026-10-01 起先在测试站点对比后，原先是逐站打开的开关，新开户不会写）。

识别本来就把照片缩到长边 ``OCR_IMG_MAX_LONG_EDGE``（2400）再读，手机原图（12–48MP、5–15MB）多出来的像素最后都被丢掉，
只白占上传和服务器解码的内存与 CPU。录入工作台与 ERP 采购 / 销售录入在浏览器里先按 EXIF 转正、长边大于 2400
才缩到 2400（高质量缩放），存成 JPEG（质量 0.92）再上传；PDF、表格、文档不动。代价：「下载原件」拿到的是缩小后的版本。
"""
import frappe

MAX_LONG_EDGE = 2400
JPEG_QUALITY = 0.92
# 库存卡、物料图片（不拿去识别、一屏几十张）：一律转 JPEG，长边 1024、质量 0.80，小图片也转（用户 2027-01-01）。网页上传口、CC 对话、
# 经服务器的同一份数，页面经启动信息 `pearnly_item_photo` 读
ITEM_PHOTO_EDGE = 1024
ITEM_PHOTO_QUALITY = 0.80


def item_photo(content: bytes, filename: str) -> tuple:
    """库存卡、物料图片没经过页面压缩的（CC 对话交的、iPhone 照片、页面解不开的）：转成同一规格的 JPEG。"""
    from pearnly_core.desk import heic

    if heic.is_heic(content):
        content, filename = heic.to_jpeg(content), heic.jpeg_name(filename)
    return shrink_image(content, filename, ITEM_PHOTO_EDGE, quality=ITEM_PHOTO_QUALITY, always=True)


def shrink_image(content: bytes, filename: str, max_long_edge: int, *, quality: float = JPEG_QUALITY, always: bool = False) -> tuple:
    """服务端拿到的照片（没经过页面压缩）缩到长边 ``max_long_edge``：``(字节, 文件名)``。按 EXIF 转正，只缩不放大；
    没超过的原样返回（``always`` 时也转成 JPEG）；读不出的报人话。"""
    import io

    from frappe import _
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(content)) as image:
            if max(image.size) <= max_long_edge and not always:
                return content, filename
            picture = ImageOps.exif_transpose(image)
            picture.thumbnail((max_long_edge, max_long_edge), Image.LANCZOS)
            if picture.mode in ("RGBA", "LA", "P"):  # 透明的地方铺白底，不变黑
                picture = picture.convert("RGBA")
                picture = Image.alpha_composite(Image.new("RGBA", picture.size, "white"), picture)
            out = io.BytesIO()
            picture.convert("RGB").save(out, "JPEG", quality=round(quality * 100))
    except Exception:
        frappe.throw(_("This photo could not be read. Save it as JPEG and upload it again."))
    return out.getvalue(), filename.rpartition(".")[0] + ".jpg" if "." in filename else filename + ".jpg"


def boot_session(boot):
    # boot 失败会让整个 Desk 打不开：这里绝不往外抛（与站点货币那份同一口径）。
    try:
        boot.pearnly_shrink_photos = {"max_long_edge": MAX_LONG_EDGE, "quality": JPEG_QUALITY}
        boot.pearnly_item_photo = {"max_long_edge": ITEM_PHOTO_EDGE, "quality": ITEM_PHOTO_QUALITY}
        # 一份文件最多多大：页面上传框读共用层同一个数（`originals.rules.UPLOAD_MAX_BYTES`，12-03 统一，不再各写一份）
        from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

        boot.pearnly_upload_max_bytes = UPLOAD_MAX_BYTES
    except Exception:
        frappe.log_error(title="pearnly_core.desk.upload.boot_session 失败")
