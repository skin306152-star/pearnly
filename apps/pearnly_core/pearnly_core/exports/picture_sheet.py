"""格子里带图的 Excel（多产品共用，配 `exports.stepped`）：图片边取边写进 xlsx（xlsx 就是 zip），最后再写表和图的位置，内存不随张数涨。

openpyxl 自己放图要把全部图片留在内存里、同一张图放几处就存几份，所以这里只用它出表，图的位置自己写（ECMA-376 DrawingML）：

- :func:`add` 写一张，回 ``[宽, 高]``；只收 JPEG（旧版 Excel 不一定显示 WebP）；
- :func:`finish` 写表与位置。图随格子移动和缩放（``twoCell``）：排序、筛选时跟着那一行走；等比缩到格子里；给了地址的点一下就打开。
"""
import io
import zipfile
from xml.sax.saxutils import quoteattr

BOX = 116                 # 一张图最大多少像素见方，约 3 厘米
ROW_POINTS = 90           # 有图那一行的行高（120 像素）
COLUMN_WIDTH = 17         # 图片那一栏的宽（约 124 像素）
GAP, EMU = 2, 9525        # 离格子边几个像素；一个像素是多少 EMU
SHEET = "xl/worksheets/sheet1.xml"
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/"


def add(pack, number, jpeg) -> list:
    """第 ``number`` 张图写进包里，回 ``[宽, 高]``。"""
    from PIL import Image

    with Image.open(io.BytesIO(jpeg)) as picture:
        if picture.format != "JPEG":
            raise ValueError("picture_sheet takes JPEG only")
        size = list(picture.size)
    pack.writestr(f"xl/media/image{number}.jpeg", jpeg, zipfile.ZIP_STORED)
    return size


def finish(pack, book, placed, sizes, links) -> None:
    """``book``：只有一张表的 openpyxl 工作簿；``placed``：``[(行, 列, 第几张)]``，行列从 1 数；``sizes``、``links``：按第几张取的
    宽高与点开的地址（没有的不带）。"""
    content = io.BytesIO()
    book.save(content)
    with zipfile.ZipFile(content) as sheet:
        for name in sheet.namelist():
            data = sheet.read(name)
            if placed and name == "[Content_Types].xml":
                data = _before(data, b"</Types>", '<Default Extension="jpeg" ContentType="image/jpeg"/><Override PartName="/xl/drawings/'
                               'drawing1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>')
            elif placed and name == SHEET:
                data = _before(data, b"</worksheet>", f'<drawing xmlns:r="{OFFICE}" r:id="rId1"/>')
            pack.writestr(name, data, zipfile.ZIP_DEFLATED)
    if not placed:
        return
    used = sorted({number for _row, _column, number in placed})
    related = [_relation(f"rId{number}", "image", f"../media/image{number}.jpeg") for number in used]
    related += [_relation(f"link{number}", "hyperlink", links[number], ' TargetMode="External"') for number in used if links.get(number)]
    _write(pack, "xl/worksheets/_rels/sheet1.xml.rels", _relations([_relation("rId1", "drawing", "../drawings/drawing1.xml")]))
    _write(pack, "xl/drawings/_rels/drawing1.xml.rels", _relations(related))
    _write(pack, "xl/drawings/drawing1.xml",
           f'<xdr:wsDr xmlns:xdr="{DRAWING}spreadsheetDrawing" xmlns:a="{DRAWING}main" xmlns:r="{OFFICE}">'
           + "".join(_anchor(at, row, column, number, sizes[number], bool(links.get(number)))
                     for at, (row, column, number) in enumerate(placed, 1)) + "</xdr:wsDr>")


def _before(data, closing, text) -> bytes:
    found = data.rfind(closing)
    if found < 0:
        raise ValueError("unexpected workbook part")
    return data[:found] + text.encode("utf-8") + data[found:]


def _relation(name, kind, target, more="") -> str:
    return f'<Relationship Id="{name}" Type="{OFFICE}/{kind}" Target={quoteattr(target)}{more}/>'


def _relations(rows) -> str:
    return f'<Relationships xmlns="{PACKAGE}">{"".join(rows)}</Relationships>'


def _write(pack, name, text) -> None:
    pack.writestr(name, (HEAD + text).encode("utf-8"), zipfile.ZIP_DEFLATED)


def _anchor(at, row, column, number, size, linked) -> str:
    scale = min(BOX / size[0], BOX / size[1], 1)
    right, bottom = (GAP + max(1, round(side * scale)) for side in size)

    def corner(name, across, down):
        return (f"<xdr:{name}><xdr:col>{column - 1}</xdr:col><xdr:colOff>{across * EMU}</xdr:colOff>"
                f"<xdr:row>{row - 1}</xdr:row><xdr:rowOff>{down * EMU}</xdr:rowOff></xdr:{name}>")

    link = f'<a:hlinkClick r:id="link{number}"/>' if linked else ""
    return (f'<xdr:twoCellAnchor editAs="twoCell">{corner("from", GAP, GAP)}{corner("to", right, bottom)}<xdr:pic><xdr:nvPicPr>'
            f'<xdr:cNvPr id="{at + 1}" name="Picture {at}">{link}</xdr:cNvPr><xdr:cNvPicPr><a:picLocks noChangeAspect="1"/></xdr:cNvPicPr>'
            f'</xdr:nvPicPr><xdr:blipFill><a:blip r:embed="rId{number}"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill><xdr:spPr>'
            f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{(right - GAP) * EMU}" cy="{(bottom - GAP) * EMU}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic><xdr:clientData/></xdr:twoCellAnchor>')


__all__ = ["BOX", "COLUMN_WIDTH", "ROW_POINTS", "add", "finish"]
