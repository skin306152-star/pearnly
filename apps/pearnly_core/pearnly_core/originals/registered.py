"""原件层的登记文件（ADR-024）：产品要一条 Frappe ``File`` 记录、原件却存在原件层（甲骨文 / 谷歌存储）时用——ERP 单据附件与
LINE 收单、Cowork 对账中心的临时文件。多产品共用。

``File`` 只存一条不到 1KB 的登记（固定前缀 + 原文件名 / 原件引用 / sha256 / 页数），文件名 ``<原件 id>.bin``：不按图片 / PDF
处理（Frappe 存图时会去 EXIF、按扩展名猜类型），原件 id 由产品给（Cowork ``CWS-``、ERP ``ERO-`` + 48 位十六进制）。产品照旧按
File 名挂附件、核对归属与权限；读内容一律经这里（:func:`content`、:func:`filename`、:func:`sha256`）。

- 下载：浏览器打开它的 ``file_url`` 时，按 Frappe 自己的私有文件规则核对能不能看（``find_file_by_url`` → ``is_downloadable``），
  通过就转到存放处的签名下载地址（``before_request`` 钩子 :func:`redirect_download`），页面上的链接、图片都不用改。
- 删除：File 删掉时（移除附件、单据删除连带、对账结束、LINE 收单作废）排一个后台任务删存放处那份；同一登记被复制成几条 File
  （复制附件、一张图里几张票，内容一样，Frappe 让它们共用同一个文件）时，最后一条删了才删。
- 这个站点没配原件层（:func:`store.where` 回 ``LOCAL``）：:func:`put` 回 ``None``，产品照旧存本机。
"""
import hashlib
import json
import re

import frappe
from werkzeug.exceptions import HTTPException
from werkzeug.utils import redirect as werkzeug_redirect

from pearnly_core.originals import store

PREFIX = b"PEARNLY-ORIGINAL\x00"
NAME = re.compile(r"(?:CWS|ERO)-[0-9a-f]{48}\.bin")
# Frappe 碰上同名文件会在扩展名前加一段随机字符，这里一并认
URL = re.compile(r"/private/files/(?:CWS|ERO)-[0-9a-f]{48}[0-9a-z]{0,12}\.bin")


def put(original_id, filename, content, *, photo=False, **fields):
    """生产手上已有字节的原件（LINE 收单、对账提交的文件）：交原件层存，建登记 File 返回。没配原件层回 ``None``（调用方照旧
    存本机）；原件层的检查不收回 ``{"status": "rejected", "code"}``；存放处一时连不上抛 ``Deferred``。iPhone 照片先转 JPEG；
    名字写成另一种图片的按内容改扩展名。``photo``：库存卡、物料图片（存放处快满时先停收这一类）。"""
    from pearnly_core.desk import heic
    from pearnly_core.originals.rules import file_extension

    from pearnly_core.originals import local_file

    if heic.is_heic(local_file.head(content, 16)):  # 磁盘上的一份先看文件头，是 iPhone 照片才整份读出来转（照片小）
        content, filename = heic.to_jpeg(local_file.as_bytes(content)), heic.jpeg_name(filename)
    filename = heic.true_name(filename, local_file.head(content, 16))  # 写着 .png 的 JPEG 按内容起名（D-185）
    stored = store.put(original_id, file_extension(filename), filename, content, **({"photo": True} if photo else {}))
    if stored is None or stored["status"] != "ok":
        return stored
    return create(original_id, filename, stored, **fields)


def create(original_id, filename, stored, **fields):
    """存放处核对通过（``store.put`` / ``store.finish_upload`` 的 ``ok`` 结论）后建登记 File（私有；``fields`` 照 File 字段）。"""
    meta = stored["meta"]
    entry = {"filename": filename, "ref": stored["ref"], "sha256": meta["sha256"], "pages": int(meta["page_count"]),
             "kind": meta["kind"], "byte_size": int(meta["byte_size"])}
    return frappe.get_doc({"doctype": "File", "file_name": original_id + ".bin", "is_private": 1,
                           "content": PREFIX + json.dumps(entry, ensure_ascii=False).encode("utf-8"),
                           **fields}).insert(ignore_permissions=True)


def copy(file, **fields):
    """再建一条内容相同的 File（复制附件、一张图里几张票各挂各的）：登记就复制登记（同一份原件，不再存一次），本机文件复制字节。"""
    doc = _doc(file)
    return frappe.get_doc({"doctype": "File", "file_name": doc.file_name, "is_private": 1, "content": _raw(doc),
                           **fields}).insert(ignore_permissions=True)


def _doc(file):
    return frappe.get_doc("File", file) if isinstance(file, str) else file


def _raw(doc):
    """盘上的原字节。``encodings=()``：官方默认会把恰好能按 UTF-8 / 1250 / 1252 解开的内容（很小的图、没压缩的 PDF）当文字转码，
    再存回去就不是原来那份了（12-24：网页一个文件拆出第 2 张时，复制出的小图打不开）。"""
    content = doc.get_content(encodings=())
    return content if isinstance(content, bytes) else content.encode("utf-8")


def entry(file):
    """登记内容（dict），不是登记文件回 ``None``（先看文件名，不读本机整份文件）。``file``：File 名或文档。"""
    file_name = frappe.db.get_value("File", file, "file_name") if isinstance(file, str) else file.file_name
    if not isinstance(file_name, str) or not NAME.fullmatch(file_name):
        return None
    content = _raw(_doc(file))
    return json.loads(content[len(PREFIX):]) if content.startswith(PREFIX) else None


def entries(names) -> dict:
    """一批 File 的登记内容 ``{File 名: dict 或 None（不是登记文件）}``，外加挂在哪张单上（``attached_to``）与本机文件的大小、名字：
    一条查询取全，登记直接读盘，不逐份建文档（打包几千张凭证用）。**不判权限**：调用方先判过这些文件所挂的单据。"""
    out = {}
    for row in frappe.get_all("File",  # bounded: 按调用方给的名单取
                              filters={"name": ["in", list(names) or [""]]}, limit_page_length=0,
                              fields=["name", "file_name", "file_url", "file_size", "attached_to_doctype", "attached_to_name"]):
        found = _registration(row)
        out[row.name] = {"attached_to": (row.attached_to_doctype, row.attached_to_name),
                         "filename": found["filename"] if found else row.file_name or "",
                         "byte_size": int(found["byte_size"] if found else row.file_size or 0), "ref": found["ref"] if found else ""}
    return out


def _registration(row):
    """查出来的一行 File（``file_name``、``file_url``）的登记内容，直接读盘；不是登记文件回 ``None``。"""
    if not (NAME.fullmatch(row.file_name or "") and URL.fullmatch(row.file_url or "")):
        return None
    with open(frappe.utils.get_files_path(row.file_url.rsplit("/", 1)[1], is_private=1), "rb") as handle:
        raw = handle.read()
    return json.loads(raw[len(PREFIX):]) if raw.startswith(PREFIX) else None


def thumbs(rows) -> dict:
    """一页图片的小图地址 ``{File 名: 地址}``，页面直接去存放处取，不经过这台。``rows``：查出来的 File（``name``、``file_name``、
    ``file_url``）。没有小图的（存本机、存谷歌、不是图片、登记读不出）不在里面，页面用大图。**不判权限**：调用方先判过。"""
    out = {}
    for row in rows:
        try:
            found = _registration(row)
        except (OSError, ValueError):
            continue
        url = store.thumb_url(found["ref"]) if found and found["kind"] == "image" else None
        if url:
            out[row.name] = url
    return out


def small_pictures(names) -> dict:
    """一批 File 的小图 ``{File 名: JPEG 或 None}``（带图的 Excel 用）：存在原件层的成批取，存本机的在这里缩。已经没有的、不是图片的、
    读不出的是 ``None``；存放处连不上照原样抛。**不判权限**：调用方先判过。"""
    from pearnly_core.originals import checks

    out, refs = dict.fromkeys(names), {}
    for row in frappe.get_all("File", filters={"name": ["in", list(out) or [""]]}, fields=["name", "file_name", "file_url"],  # bounded: 按调用方给的名单取
                              limit_page_length=0):
        try:
            found = _registration(row)
            if found:
                if found["kind"] == "image":
                    refs[row.name] = found["ref"]
            else:
                out[row.name] = checks.sheet_picture(_raw(_doc(row.name)))  # loop-query: 只有存本机的，调用方一批几十张
        except (OSError, ValueError, frappe.DoesNotExistError, frappe.ValidationError):
            continue  # 这一张读不出：那一格写明，不连累别的（`checks.Rejected` 也是 ValueError）
    pictures = store.small(refs.values())
    out.update({name: pictures.get(ref) for name, ref in refs.items()})
    return out


def filename(file):
    """给人看、按扩展名认类型用的原文件名。"""
    doc = _doc(file)
    found = entry(doc)
    return found["filename"] if found else doc.file_name or ""


def content(file):
    """整份原件字节（在这台解析 / 交谷歌识别要用的地方）：登记的从存放处取回，本机的读盘。"""
    doc = _doc(file)
    found = entry(doc)
    return store.read(found["ref"]) if found else _raw(doc)


def sha256(file):
    doc = _doc(file)
    found = entry(doc)
    return found["sha256"] if found else hashlib.sha256(_raw(doc)).hexdigest()


def stored(file):
    """交识别带的引用：甲骨文 ``(对象名, sha256)``、谷歌存储 ``(桶, 对象名, 版本号, sha256)``；本机文件回 ``None``。"""
    found = entry(file)
    parsed = store.parse(found["ref"]) if found else None
    if not parsed:
        return None
    place, value = parsed
    return value if place == store.ORACLE else (*value, found["sha256"])


def pages(file):
    found = entry(file)
    return found["pages"] if found else None


def page_image(file, page):
    """PDF 一页的预览：甲骨文的回签名地址（那边画、存）；谷歌存储的在 Cloud Run 上画、回 ``data:`` 图；本机文件回 ``None``
    （产品照旧自己画）。页号不对抛 ``ValueError``。"""
    import base64

    found = entry(file)
    if not found:
        return None
    if not 1 <= int(page) <= found["pages"]:
        raise ValueError("page")
    url = store.preview_url(found["ref"], found["kind"], int(page))
    if url:
        return url
    drawn = store.render(found["ref"], found["sha256"], found["kind"], int(page))
    if "png" not in drawn:
        raise ValueError(drawn.get("code") or "preview")
    from pearnly_core.originals.checks import preview_type

    return f"data:{preview_type(drawn['png'])};base64," + base64.b64encode(drawn["png"]).decode("ascii")


class _Redirect(HTTPException):
    """``before_request`` 里转走：Frappe 顶层对 werkzeug 的 HTTPException 直接取响应（同 ``login_redirect``）。"""

    def __init__(self, location):
        super().__init__()
        self.location = location

    def get_response(self, environ=None, scope=None):
        response = werkzeug_redirect(self.location, 302)
        response.headers["Cache-Control"] = "private, no-store"
        return response


def redirect_download():
    """打开登记文件的 ``file_url``：按 Frappe 私有文件同样的规则核对能不能看，能看就转到存放处的签名下载地址
    （几分钟有效，带原文件名）。不能看 / 不是登记：不管，Frappe 照常处理（回无权限）。"""
    request = getattr(frappe.local, "request", None)
    if request is None or not URL.fullmatch(request.path or "") or frappe.session.user == "Guest":
        return
    from frappe.core.doctype.access_log.access_log import make_access_log
    from frappe.core.doctype.file.utils import find_file_by_url

    file = find_file_by_url(request.path, name=frappe.form_dict.fid)
    found = entry(file) if file else None
    if not found:
        return
    make_access_log(doctype="File", document=file.name, file_type="bin")
    raise _Redirect(store.download_url(found["ref"], found["filename"]))


def _shared(doc) -> bool:
    """还有别的登记指着同一份原件（复制登记的内容一样，Frappe 的内容哈希相同）。"""
    return bool(frappe.db.count("File", {"content_hash": doc.content_hash, "name": ["!=", doc.name]}))


def discard(file, flags=None) -> None:
    """到期、超出张数的清理用（`originals.retention`；``flags`` 带给这条 File 的删除，产品自己的钩子凭它放行）：先删存放处那份、再删 File。存放处删不掉就抛出、登记还在，下次再来；平时删附件是反过来
    （先删登记、排任务删存放处），任务失败就再也找不到那份。别的登记还指着时只删这条登记。还有 Link 字段指着就抛 ``LinkExistsError``，
    要在删存放处**之前**查：`delete_doc` 自己也查，但那时图已经没了。"""
    from frappe.model.delete_doc import check_if_doc_is_dynamically_linked, check_if_doc_is_linked

    doc = _doc(file)
    check_if_doc_is_linked(doc)
    check_if_doc_is_dynamically_linked(doc)
    found = entry(doc)
    alone = bool(found) and not _shared(doc)
    if alone:
        store.delete([found["ref"]])  # 已经删了：`RegisteredFile.on_trash` 不再排任务
    frappe.delete_doc("File", doc.name, ignore_permissions=True, delete_permanently=True, flags={**(flags or {}), "original_deleted": alone})


class RegisteredFile:
    """File 的扩展（``extend_doctype_class``）：iPhone 照片存盘之前先转 JPEG（`desk.heic`）；登记的最后一条删掉时，排后台任务删存放处那份（提交后才排；删不掉照任务队列
    重试 / 记失败）。要在 Frappe 删本机那份之前读出登记，所以不能用 ``on_trash`` 文档事件（那时盘上已删）。"""

    def before_insert(self):
        from pearnly_core.desk import heic

        heic.convert_file(self)  # 官方的 before_insert 里就存盘了，要赶在它前面
        return super().before_insert()

    def save_file(self, *args, **kwargs):
        try:
            return super().save_file(*args, **kwargs)
        except (frappe.ValidationError, frappe.PermissionError):
            raise  # 业务上的拒绝照原话
        except Exception:
            from pearnly_core.desk import heic

            heic.refuse_broken(self)  # 是坏图就换成给人看的那句；不是的照原样抛
            raise

    def on_trash(self):
        found = entry(self) if NAME.fullmatch(self.file_name or "") else None
        shared = found and (self.flags.get("original_deleted") or _shared(self))
        self.flags.disk_after_commit = True
        try:
            result = super().on_trash()
        finally:
            self.flags.pop("disk_after_commit", None)
        if found and not shared:
            frappe.enqueue("pearnly_core.originals.registered.purge", queue="short", enqueue_after_commit=True,
                           refs=[found["ref"]])
        return result

    def delete_file_from_filesystem(self, only_thumbnail=False):
        """删除时盘上那份等删除真提交了才删（11-28 B ②）：Frappe 在 ``on_trash`` 里当场删盘，事务随后被回滚（整笔重来、
        用尽回「请稍后重试」）时 File 记录回来了、盘上已没有——附件打不开；登记文件还带着原件引用，重来那次读不到，存放处那份
        再也删不掉。回滚会清掉提交后回调，盘上原样不动；提交那一刻还有别的 File 指着同一路径就留着。"""
        remove = super().delete_file_from_filesystem
        if not self.flags.get("disk_after_commit"):
            return remove(only_thumbnail=only_thumbnail)
        url, name = self.file_url, self.name

        def after_commit():
            if frappe.db.exists("File", name):
                return  # 删除被回滚到保存点、又整笔提交了：这条还在，什么都不删
            keep = only_thumbnail or (url and frappe.db.exists("File", {"file_url": url}))
            remove(only_thumbnail=bool(keep))

        frappe.db.after_commit.add(after_commit)


def purge(refs):
    store.delete(refs)


__all__ = ["content", "copy", "create", "discard", "entries", "entry", "filename", "page_image", "pages", "purge", "put",
           "RegisteredFile", "redirect_download", "sha256", "small_pictures", "stored", "thumbs"]
