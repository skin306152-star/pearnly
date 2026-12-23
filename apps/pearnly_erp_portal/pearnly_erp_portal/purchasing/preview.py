"""Read-only PDF page images for the legacy purchase viewer, under File scope."""
import base64

import frappe
from frappe import _
from pearnly_core.desk import heic
from pearnly_core.originals import checks, frames, registered
from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.purchasing import access, files


def page_image(file, page=1):
    guard.require("purchase.read")
    attached = frappe.get_doc("File", file)
    attached.check_permission("read")
    context = None
    if attached.attached_to_doctype == "Purchase Document":
        context = access.get_document(attached.attached_to_name)
        if not any(row.file == attached.name for row in context.attachments):
            frappe.throw(_("Not permitted"), frappe.PermissionError)
    elif attached.attached_to_doctype == "ERP LINE Intake":
        from pearnly_erp_portal.integrations import intake

        context = intake._get(attached.attached_to_name)
        if context.direction != "purchase" or context.source_file != attached.file_url:
            frappe.throw(_("Not permitted"), frappe.PermissionError)
    attached = files.upload({"file": file}, context)
    found = registered.entry(attached)
    if found:
        # 原件在原件层（ADR-024）：甲骨文那边画（回签名地址）、谷歌存储的由 Cloud Run 画，这台不读原件、不渲染
        # 照片 / TIFF 也由那边画（浏览器显示不了 TIFF，12-03 拼车 E7 F3「无法加载预览」）
        if found["kind"] not in ("pdf", "image"):
            frappe.throw(_("Invalid file"))
        try:
            return {"page": int(page), "pages": found["pages"], "image": registered.page_image(attached, int(page))}
        except (ValueError, TypeError):
            frappe.throw(_("Invalid value"))
    content = attached.get_content(encodings=())  # 原字节，不按文字转码（同 `registered._raw`）
    if isinstance(content, str):
        content = content.encode("utf-8")
    if len(content) > UPLOAD_MAX_BYTES:  # 同上传上限（共用层一份，12-03 由 20MB 统一）
        frappe.throw(_("Invalid file"))
    if heic.is_raster(content):  # 存本机的 TIFF / BMP：浏览器显示不了，这里画（同原件层的照片预览；多页 TIFF 按页）
        try:
            number = int(page)
            picture = checks.render_page("image", content, number)
        except (checks.Rejected, ValueError, TypeError):
            frappe.throw(_("Invalid file"))
        return {"page": number, "pages": frames.count(content), "image": f"data:{checks.preview_type(picture)};base64,"
                                                + base64.b64encode(picture).decode("ascii")}
    if not content.startswith(b"%PDF-"):
        frappe.throw(_("Invalid file"))
    try:
        number = int(page)
    except (ValueError, TypeError):
        frappe.throw(_("Invalid value"))
    # Already pinned in the platform image; no new renderer/dependency or paid IO.
    import pymupdf

    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            if document.needs_pass or not 1 <= number <= document.page_count:
                frappe.throw(_("Invalid value"))
            source = document[number - 1]
            scale = min(2, 1800 / max(source.rect.width, source.rect.height, 1))
            image = source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return {"page": number, "pages": document.page_count,
                    "image": "data:image/png;base64," + base64.b64encode(image.tobytes("png")).decode("ascii")}
    except (pymupdf.FileDataError, RuntimeError):
        frappe.throw(_("Invalid file"))
