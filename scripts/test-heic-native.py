"""iPhone 照片（HEIC）在真站点上收下来必须已经是 JPEG，图片格里不留破图（D-156，2026-12-27）。

转换原来挂在 ``File.before_insert`` 文档事件上，框架先存盘再跑事件，只有真站点看得出来。按产品跑对应的几段，结束时回滚、删掉盘上的。
用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import base64
import io
import os
import sys
import uuid
from unittest.mock import patch

import frappe

# tests/fixtures/synthetic-64x48.heic（合成纯色图）；实验栈里没有挂 tests 目录
SAMPLE = base64.b64decode("AAAAJGZ0eXBoZWljAAAAAG1pZjFNaVBybWlhZk1pSEJoZWljAAABhm1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAHBpY3QAAAAAAAAAAAAAAAAAAAAAJGRpbmYAAAAcZHJlZgAAAAAAAAABAAAADHVybCAAAAABAAAADnBpdG0AAAAAAAEAAAAjaWluZgAAAAAAAQAAABVpbmZlAgAAAAABAABodmMxAAAAAOZpcHJwAAAAxWlwY28AAAATY29scm5jbHgAAgACAAaAAAAADGNsbGkAywBAAAAAFGlzcGUAAAAAAAAAQAAAADAAAAAJaXJvdAAAAAAQcGl4aQAAAAADCAgIAAAAcWh2Y0MBA3AAAACwAAAAAAAe8AD8/fj4AAALA6AAAQAXQAEMAf//A3AAAAMAsAAAAwAAAwAecCShAAEAI0IBAQNwAAADALAAAAMAAAMAHqAUIEHBjE4h7kWVTcCAgYAgogABAAlEAcBhcshEU2QAAAAZaXBtYQAAAAAAAAABAAEGgQIDBYaEAAAAHmlsb2MAAAAARAAAAQABAAAAAQAAAboAAAAuAAAAAW1kYXQAAAAAAAAAPgAAACooAa+i8kaBfP/n+//93H7L40pPsNrRLIE++Qmf/ylE/p/9Pm4HCZqbVH4=")
JPEG = b"\xff\xd8\xff"
MADE, LEFT = [], []


def keep(name, content, **fields):
    file = frappe.get_doc({"doctype": "File", "file_name": name, "is_private": 1, "content": content, **fields})
    file.insert(ignore_permissions=True)
    MADE.append(file)
    return file


def on_disk(file):
    with open(file.get_full_path(), "rb") as handle:
        return handle.read()


def refused(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except Exception as error:  # noqa: BLE001
        frappe.clear_messages()
        return str(error) or type(error).__name__
    return ""


def tag():
    return uuid.uuid4().hex[:10]


def tiff():
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(out, "TIFF")
    return out.getvalue()


def native():
    """三个产品都走的原生上传：盘上、文件名、网址都是 JPEG；转不了的当场退，不留 File。"""
    for body, extra in ((SAMPLE, {}), (base64.b64encode(SAMPLE).decode(), {"decode": True})):
        file = keep(f"{tag()}.HEIC", body, **extra)
        assert on_disk(file)[:3] == JPEG, on_disk(file)[:12]
        assert file.file_name.endswith(".jpg") and file.file_url.endswith(".jpg") and file.file_type in ("JPG", "JPEG"), (file.file_name, file.file_url, file.file_type)
    name = tag()
    assert refused(keep, f"{name}.heic", SAMPLE[:120]), "a damaged photo was stored"
    assert not frappe.db.exists("File", {"file_name": ["like", name + "%"]})
    for broken in (b"not a picture", JPEG + b"\0" * 300):  # 坏的 .jpg：那句话，不是框架打开它时抛的错（页面上会是 500）
        assert "JPEG" in refused(keep, f"{name}.jpg", broken)
    assert not frappe.db.exists("File", {"file_name": ["like", name + "%"]})
    text = keep(f"{tag()}.txt", b"plain")
    assert on_disk(text) == b"plain"


def erp():
    from pearnly_core.originals import registered
    from pearnly_erp_portal.inventory import count, line_photos
    from pearnly_erp_portal.products import photos
    from pearnly_erp_portal.recognition import originals

    good, fake, scan = keep(f"{tag()}.heic", SAMPLE), keep(f"{tag()}.png", b"not a picture"), keep(f"{tag()}.tif", tiff())
    line_photos.check([{"photo": good.name}])
    assert "JPEG" in refused(line_photos.check, [{"photo": fake.name}])
    rows = [{"photo": scan.name}, {"photo": good.name}]  # TIFF 浏览器显示不了：转成 JPEG，行上换成新的那条
    line_photos.check(rows)
    turned = frappe.get_doc("File", rows[0]["photo"])
    MADE.append(turned)
    assert turned.name != scan.name and on_disk(turned)[:3] == JPEG and turned.file_name.endswith(".jpg") and not frappe.db.exists("File", scan.name)
    assert rows[1]["photo"] == good.name
    # 商品页换图：好的挂上，坏的退回
    product = "HEIC-" + tag()
    photos.attach(product, good.file_url)
    assert frappe.db.get_value("File", good.name, "attached_to_name") == product
    assert "JPEG" in refused(photos.attach, product, fake.file_url, good.file_url)
    second = keep(f"{tag()}.tif", tiff())
    photos.attach(product, second.file_url, good.file_url)
    # 挂在别处、这个人打不开的私有图：不转、不给一份副本
    theirs = keep(f"{tag()}.tif", tiff() + b"\0\0", attached_to_doctype="User", attached_to_name="Administrator")
    before = frappe.db.count("File")
    frappe.set_user("cashier@erp.regression")
    photos.attach("HEIC-" + tag(), theirs.file_url)
    frappe.set_user("Administrator")
    assert frappe.db.count("File") == before and frappe.db.exists("File", theirs.name)
    now = frappe.get_doc("File", frappe.db.get_value("File", {"attached_to_name": product, "file_name": ["like", "%.jpg"], "file_url": ["!=", good.file_url]}))
    MADE.append(now)
    assert on_disk(now)[:3] == JPEG and now.attached_to_field == "image_url"
    photos.attach(product, "https://example.com/x.jpg", good.file_url)
    # 盘点照片：已上传的地址、手机页直接给的数据
    sent = keep(f"{tag()}.heic", SAMPLE)
    assert count._store_photos([sent.file_url]) == [sent.name]
    names = count._store_photos([base64.b64encode(SAMPLE).decode()])
    MADE.extend(frappe.get_doc("File", name) for name in names)
    assert registered.content(names[0])[:3] == JPEG
    assert refused(count._store_photos, [fake.file_url]) and refused(count._store_photos, [base64.b64encode(b"not a picture").decode()])
    third = keep(f"{tag()}.tif", tiff())
    for value in (third.file_url, base64.b64encode(tiff() + b"\0").decode()):
        kept = frappe.get_doc("File", count._store_photos([value])[0])
        MADE.append(kept)
        assert on_disk(kept)[:3] == JPEG
    # 库存单附件、物料图片的上传口（没配原件层的站点）
    from types import SimpleNamespace

    def upload(name, body):
        incoming = SimpleNamespace(filename=name, stream=io.BytesIO(body))
        with patch.object(frappe.local, "request", SimpleNamespace(files={"file": incoming}), create=True), patch.object(registered, "put", lambda *a, **k: None):
            return originals.upload("stock_in", "heic-" + tag())

    done = frappe.get_doc("File", upload("IMG_0001.HEIC", SAMPLE)["name"])
    MADE.append(done)
    assert on_disk(done)[:3] == JPEG
    MADE.append(frappe.get_doc("File", upload("scan.tif", tiff())["name"]))  # 附件里的扫描件照收
    assert "JPEG" in refused(upload, "x.jpg", b"not a picture") and "JPEG" in refused(upload, "x.heic", SAMPLE[:120])


def cowork():
    from pearnly_core.desk import heic

    assert heic.viewable_file(keep(f"{tag()}.heic", SAMPLE).name)
    assert not heic.viewable_file(keep(f"{tag()}.png", b"not a picture").name)
    scan = keep(f"{tag()}.tif", tiff())
    turned = frappe.get_doc("File", heic.as_photo(scan.name))
    MADE.append(turned)
    assert on_disk(turned)[:3] == JPEG and not frappe.db.exists("File", scan.name)
    # 同一请求重发：原来那条已经换成转好的，认得出已经挂上，不报错、不多一张
    from types import SimpleNamespace

    from pearnly_cowork.stocktake import counting

    sent, name = keep(f"{tag()}.tif", tiff() + b"\0\0\0"), "ENTRY-" + tag()
    with patch.object(counting.service, "_task", lambda task: task), patch.object(counting.service, "_linked", lambda *a: SimpleNamespace(name=name)), \
            patch.object(counting.service, "contract", lambda *a: name):
        assert counting.attach_photos("T", name, [sent.file_url]) == 1
        assert counting.attach_photos("T", name, [sent.file_url]) == 0
    MADE.extend(frappe.get_doc("File", one) for one in frappe.get_all("File", filters={"attached_to_name": name}, pluck="name"))
    held = keep(f"{tag()}.tif", tiff() + b"\0", attached_to_doctype="User", attached_to_name="Administrator")
    MADE.append(frappe.get_doc("File", heic.as_photo(held.name)))
    assert frappe.db.exists("File", held.name)  # 挂着别处的原件不删
    assert heic.as_photo(keep(f"{tag()}.png", b"broken").name) is None
    assert heic.viewable_file(keep(f"{tag()}.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>").name)
    originals()


def originals():
    """Cowork 原件（没配原件层的站点存本机）：带 EXIF、带方向的 .jpg 一个字节不改地存下、读得回；坏的说那句话（12-28 集成审查）。"""
    from PIL import Image

    from pearnly_core.originals import store
    from pearnly_cowork.files import service
    from pearnly_cowork.access import scope

    out, exif = io.BytesIO(), Image.Exif()
    exif[0x0112], exif[270] = 6, "Synthetic evidence"
    Image.new("RGB", (40, 30), (10, 20, 30)).save(out, "JPEG", exif=exif)
    with patch.object(store, "put", lambda *a, **k: None):
        made = service.create(scope.default_workspace(), "photo.jpg", out.getvalue(), tag())
        source = frappe.get_doc("Cowork Source File", made["name"])
        stored = frappe.get_doc("File", source.stored_file)
        LEFT.append(stored.get_full_path())  # 受保护，不能照别的那样删；回滚时框架自己删
        assert service.read_bytes(source) == out.getvalue()
        assert refused(service.create, scope.default_workspace(), "broken.jpg", b"not a picture", tag())


def dms():
    from pearnly_core import line_session
    from pearnly_dms.intake import flow, scan

    with patch.object(scan, "_binding", lambda user: {"user_id": "x"}), patch.object(line_session, "get_session", lambda user: {"state": "collecting"}), \
            patch.object(flow, "merge_session", lambda *a, **k: None):
        before = set(scan._directory().glob("*"))
        scan.store_upload("U-heic", SAMPLE)
        new = set(scan._directory().glob("*")) - before
        assert len(new) == 1 and new.copy().pop().read_bytes()[:3] == JPEG
        new.pop().unlink()
        try:
            scan.store_upload("U-heic", SAMPLE[:120])
        except scan.ScanError as error:
            assert error.code == "dms_scan.not_image"
        else:
            raise AssertionError("a damaged photo was taken")


if __name__ == "__main__":
    frappe.init(site=sys.argv[1], sites_path=".")
    frappe.connect()
    try:
        native()
        {"erp": erp, "cowork": cowork, "dms": dms}[frappe.conf.get("pearnly_product")]()
        print("ok")
    finally:
        frappe.db.rollback()
        for made in MADE:
            made.delete_file_from_filesystem()
        assert not [path for path in LEFT if os.path.exists(path)], LEFT
        frappe.destroy()
