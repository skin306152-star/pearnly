"""「上传与导入」三档真跑（性能与量大第 2 类）：在回归实验栈里直接调产品入口，记秒数、查询条数与做完的行数。

    docker compose -p <栈> -f infrastructure/compose/regression-lab.yml exec -T -w /home/frappe/frappe-bench/sites bench \\
        ../env/bin/python /workspace/scripts/perf/scale_imports.py erp.regression.localhost --case products --rows 1000

- 先跑 `seed_big_company.py`（表规模同线上）。每跑一次用新的编码前缀，不和前几次的撞；数据留在实验栈里（表越跑越大，正好看变慢）。
- 文件按真的走一遍：生成 xlsx → 存成本人的私有 File → 调页面调的那个接口。排后台的，接口回得多快与任务跑多久分开记。
- `--limit` 秒（默认 600）到了就中止，记「超时」与做到第几行，不当作跑完。
- `--times`：同一个进程里连跑几次（第一次算预热）。每次一行 `SCALE {json}`。

只在任务自有的回归实验栈跑；不调识别、不连外网、不写账套。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import signal
import time

if os.environ.get("PEARNLY_REGRESSION_LAB") != "1":
    raise SystemExit("Requires the task-owned regression laboratory")

import frappe  # noqa: E402

CASES = {}


class TooSlow(BaseException):
    """到时限了。继承 BaseException：产品里逐行接住 Exception 的地方接不住它。"""


def case(product):
    def keep(fn):
        CASES[fn.__name__] = (product, fn)
        return fn
    return keep


def sheet(header, rows) -> bytes:
    from openpyxl import Workbook

    book = Workbook(write_only=True)
    page = book.create_sheet()
    page.append(header)
    for row in rows:
        page.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def stored(name, content) -> str:
    doc = frappe.get_doc({"doctype": "File", "file_name": name, "is_private": 1, "content": content}).insert(ignore_permissions=True)
    frappe.db.commit()
    return doc.file_url


def sent(content, filename, **form):
    """装成浏览器发来的 multipart 请求。"""
    from werkzeug.test import EnvironBuilder
    from werkzeug.wrappers import Request

    frappe.local.request = Request(EnvironBuilder(method="POST", data={"file": (io.BytesIO(content), filename), **form}).get_environ())


class Meter:
    def __init__(self, limit):
        self.limit, self.queries, self.parts = limit, 0, {}

    def __call__(self, label, fn, *args, **kwargs):
        """量一段：``parts[label] = {s, queries}``；超时也记下。"""
        db, original, started, before = frappe.db, frappe.db.sql, time.perf_counter(), self.queries

        def counted(*a, **k):
            self.queries += 1
            return original(*a, **k)

        def stop(*_):
            raise TooSlow

        db.sql = counted
        signal.signal(signal.SIGALRM, stop)
        signal.alarm(self.limit)
        slow = False
        try:
            return fn(*args, **kwargs)
        except TooSlow:
            slow = True
            frappe.db.close()   # 掐在一条查询中间，这条连接不能再用
            frappe.connect(set_admin_as_user=False)
            return None
        finally:
            signal.alarm(0)
            db.sql = original
            self.parts[label] = {"s": round(time.perf_counter() - started, 2), "queries": self.queries - before,
                                 **({"timeout": True} if slow else {})}


def through(meter, fn, *args, **kwargs):
    """调接口；排了后台的当场把那个任务跑掉，分开记（request = 人等接口多久，job = 后台跑多久）。回最后的结果。"""
    queued, original = [], frappe.enqueue

    def enqueue(method, *rest, **given):  # 只截下「带 job 的后台导入」，框架自己排的（删文件顺手排的那些）照旧
        return queued.append((method, given)) if "job" in given else original(method, *rest, **given)

    frappe.enqueue = enqueue
    try:
        made = meter("request", fn, *args, **kwargs)
        frappe.db.commit()
    finally:
        frappe.enqueue = original
    if not queued:
        return made
    method, given = queued[0]
    own = {key: value for key, value in given.items() if key not in ("queue", "timeout", "enqueue_after_commit", "job_id")}
    meter("job", frappe.get_attr(method), **own)
    frappe.db.commit()
    # 改前那一版的进度接口在 inventory.api，改后在共用层：两版都量得了
    try:
        ask = frappe.get_attr("pearnly_core.desk.sheet_import.state")
    except Exception:  # noqa: BLE001
        ask = frappe.get_attr("pearnly_erp_portal.inventory.api.api_stock_count_import_state")
    state = meter("state", ask, own["job"])
    return {**made, **{key: value for key, value in state.items() if key not in ("done", "total")}}


# ---------------------------------------------------------------- ERP


def erp_company():
    found = frappe.get_all("ERP Company", filters={"company_name": "บริษัท นิว ลิงค์ ทดสอบประสิทธิภาพ จำกัด"}, pluck="name")
    if not found:
        raise SystemExit("run seed_big_company.py first")
    from pearnly_erp_portal.masters import company as companies

    companies.set_active_company(found[0])
    frappe.db.commit()
    places = frappe.get_all("ERP Warehouse", filters={"company": found[0]}, fields=["name", "warehouse_name"], order_by="creation asc")
    return found[0], places


@case("erp")
def products(n, tag, meter, share=1.0):
    """物料页「导入」：名称、内部编码、条码、单位、分类（20 个）、售价。"""
    from pearnly_erp_portal.products import service

    erp_company()
    url = stored(f"{tag}.xlsx", sheet(["product_name", "internal_code", "code_value", "unit", "category", "unit_price"],
                                     ([f"สินค้านำเข้า {tag} {i:05d}", f"{tag}-{i:05d}", f"B{tag}{i:05d}", "ชิ้น", f"หมวด {i % 20:02d}", 10 + i % 90]
                                      for i in range(n))))
    done = through(meter, service.api_import_products, file_url=url)
    return {"created": done.get("created") if done else frappe.db.count("ERP Product", {"internal_code": ["like", f"{tag}-%"]}),
            "failed": done and done.get("failed"), "errors": done and (done.get("errors") or [])[:2],
            "status": done and done.get("status"), "error": done and done.get("error")}


@case("erp")
def count(n, tag, meter, share=0.5):
    """盘点页「上传导入」。``share``：表里有多少是系统里没有的物料（0 / 0.5 / 1）。接口回得多快与后台进多久分开量。"""
    from pearnly_erp_portal.inventory import api

    company, places = erp_company()
    old = frappe.get_all("ERP Product", filters={"is_active": 1, "express_company": ["in", ["", None]]}, fields=["code", "product_name"],
                         order_by="name asc", limit_page_length=n)
    new = round(n * share)
    rows = [[None, f"{tag}-{i:05d}", f"สินค้านับใหม่ {tag} {i:05d}", "ชิ้น", 5, 4 + i % 3, places[0].warehouse_name] for i in range(new)]
    rows += [[one.code, None, one.product_name, "ชิ้น", 5, 4 + i % 3, places[0].warehouse_name] for i, one in enumerate(old[:n - new])]
    url = stored(f"{tag}.xlsx", sheet(["product_code", "internal_code", "product_name", "unit", "book_qty", "counted_qty", "warehouse"], rows))
    made = through(meter, api.api_create_stock_count, title=f"count {tag}", warehouse=places[0].name, file_url=url)
    return {"rows": made.get("rows"), "counted": made.get("counted"), "problems": len(made.get("problems") or []),
            "status": made.get("status"), "error": made.get("error"), "new": new,
            "lines": frappe.db.count("ERP Stock Count Item", {"count": made["name"]})}


@case("erp")
def opening(n, tag, meter, share=0):
    """期初：读文件 → 预览 → 提交（上限 5,000 行）。物料现造，各放一笔。"""
    from pearnly_erp_portal.inventory import api

    company, places = erp_company()
    made = bare_products(n, tag)
    url = stored(f"{tag}.xlsx", sheet(["product_code", "unit", "qty", "unit_cost"], ([code, "ชิ้น", "12", "35.5"] for _name, code in made)))
    day = frappe.utils.nowdate()
    rows = (meter("read", api.api_read_stock_opening_file, url) or {}).get("rows")
    seen = rows and meter("preview", api.api_preview_stock_opening, places[1].name, day, rows)
    frappe.db.commit()
    done = seen and seen["valid"] and through(meter, api.api_submit_stock_opening, places[1].name, day, rows, seen["review_token"])
    frappe.db.commit()
    return {"valid": seen and seen["valid"], "created": done and done.get("created"), "error": done and done.get("error")}


def bare_products(n, tag):
    from seed_big_company import insert

    now, user = frappe.utils.now(), frappe.session.user
    made = [(f"PRD-{tag}-{i:05d}", f"{tag}-{i:05d}") for i in range(n)]
    insert("tabERP Product", ["name", "creation", "modified", "owner", "modified_by", "docstatus", "product_name", "code", "code_key", "unit",
                              "base_unit", "is_active"],
           [[name, now, now, user, user, 0, f"สินค้า {code}", code, f"|{code}", "ชิ้น", "ชิ้น", 1] for name, code in made])
    return made


@case("erp")
def units(n, tag, meter, share=0):
    """按台期初登记（上限 2,000 台）：一件物料在一个仓有 n 台，交一份逐台的表。"""
    from pearnly_erp_portal.inventory import contracts, serials
    from seed_big_company import insert

    company, places = erp_company()
    name = bare_products(1, tag)[0][0]
    now, user = frappe.utils.now(), frappe.session.user
    insert("tabERP Stock Balance", ["name", "creation", "modified", "owner", "modified_by", "docstatus", "product", "warehouse",
                                    "qty_on_hand", "cost_known", "unit_cost", "value", "last_movement_at"],
           [[contracts.position_name("BAL", name, places[0].name), now, now, user, user, 0, name, places[0].name, n, 1, 5, 5 * n, now]])
    url = stored(f"{tag}.xlsx", sheet(["serial_no", "secondary_no", "color", "warehouse"],
                                     ([f"V{tag}{i:06d}", f"E{tag}{i:06d}", "แดง", places[0].warehouse_name] for i in range(n))))
    meter("stock", serials.api_opening_stock, name)
    done = through(meter, serials.api_turn_on_from_file, product=name, file_url=url, kind="vehicle")
    return {"registered": done and done.get("registered"), "error": done and done.get("error")}


def photo(megabytes) -> bytes:
    """一张约这么大的 JPEG（噪点图压不小，大小可控）。"""
    from PIL import Image

    side = 1000
    while True:
        out = io.BytesIO()
        Image.frombytes("RGB", (side, side), os.urandom(side * side * 3)).save(out, "JPEG", quality=90)
        if out.tell() >= megabytes * 1024 * 1024 * 0.95:
            return out.getvalue()
        side = int(side * max(1.03, (megabytes * 1024 * 1024 / out.tell()) ** 0.5))


@case("erp")
def files(n, tag, meter, share=0):
    """各上传接口收一份 n MB 的照片。"""
    from uuid import uuid4

    from pearnly_core.payments import proof
    from pearnly_erp_portal.collection import api as collection
    from pearnly_erp_portal.inventory import api as stock
    from pearnly_erp_portal.purchasing import api as purchasing
    from pearnly_erp_portal.sales import api as sales
    from pearnly_erp_portal.work import api as work

    erp_company()
    out, size = {}, 0
    calls = {"stock": lambda: stock.api_stock_upload("in", str(uuid4())), "purchase": lambda: purchasing.api_purchase_upload(str(uuid4())),
             "sale": lambda: sales.api_sale_upload(str(uuid4())), "voucher": collection.api_collection_voucher_upload, "proof": proof.upload,
             "work": lambda: work.attach(card(work, tag))}
    for label, call in calls.items():
        content = photo(n)
        size = len(content)
        sent(content, f"{tag}.jpg")
        try:
            meter(label, call)
            frappe.db.commit()
        except Exception as error:  # noqa: BLE001 - 一个接口拒收不挡其余的，原话照记
            frappe.db.rollback()
            out[label] = f"{type(error).__name__}: {error}"[:160]
    return {"mb": round(size / 1024 / 1024, 1), "refused": out}


def card(work, tag):
    board = work.boards_list()
    board = (board.get("boards") if isinstance(board, dict) else board)[0]["name"]
    from pearnly_erp_portal.work import service

    column = frappe.get_all(service.COLUMN, filters={"board": board}, pluck="name", limit_page_length=1)[0]
    made = work.create(f"card {tag}", column)
    frappe.db.commit()
    return made["name"]


@case("erp")
def links(n, tag, meter, share=0):
    """任务卡上已有 n 个附件时，再加一个链接、一份文件。"""
    from pearnly_erp_portal.work import api as work

    return crowded(work, card(work, tag), n, tag, meter)


def crowded(work, name, n, tag, meter):
    for at in range(n):
        work.attach_link(name, f"https://example.test/{tag}/{at}", f"link {at}")
    frappe.db.commit()
    meter("link", work.attach_link, name, f"https://example.test/{tag}/last", "last")
    sent(photo(1), f"{tag}.jpg")
    shown = meter("file", work.attach, name)
    frappe.db.commit()
    return {"attachments": len(shown or [])}


@case("erp")
def entry_files(n, tag, meter, share=0):
    """库存单附件（一张单最多 10 个）：挂 n 个、列出、删一个。"""
    from pearnly_erp_portal.inventory import api

    _company, places = erp_company()
    product = frappe.get_all("ERP Product", filters={"is_active": 1, "express_company": ["in", ["", None]]}, pluck="name", limit_page_length=1)[0]
    made = api.api_create_stock_entry(direction="in", warehouse=places[0].name, lines=[{"product": product, "qty": 1, "unit_cost": 1}], submit=0, posting_date=frappe.utils.nowdate())
    name = made.get("name") or made.get("entry")
    kept = [frappe.get_doc({"doctype": "File", "file_name": f"{tag}-{i}.jpg", "is_private": 1, "content": photo(1)}).insert(ignore_permissions=True).name
            for i in range(n)]
    frappe.db.commit()
    meter("add", api.api_add_stock_entry_files, name, kept)
    listed = meter("list", api.api_stock_entry_files, name)
    left = meter("remove", api.api_remove_stock_entry_file, name, kept[0])
    return {"listed": len(listed), "left": len(left)}


@case("erp")
def chat(n, tag, meter, share=0):
    """对话里传一份 n 行的表：上传、预览、发出前移除（实验栈的假智能体，不调模型）。"""
    from pearnly_core.assistant import api

    erp_company()
    session = api.create()
    frappe.db.commit()
    session = session.get("name") or session.get("session_id") or session.get("id")
    sent(sheet(["code", "name", "qty"], ([f"{tag}-{i}", f"สินค้า {i}", i] for i in range(n))), f"{tag}.xlsx")
    up = meter("upload", api.upload, session)
    frappe.db.commit()
    file = up["fileId"]
    shown = meter("preview", api.preview, session, file)
    meter("drop", api.drop_upload, session, file)
    frappe.db.commit()
    return {"preview": sorted(shown) if isinstance(shown, dict) else type(shown).__name__}


# ---------------------------------------------------------------- Cowork


@case("cowork")
def cowork_links(n, tag, meter, share=0):
    """Cowork 任务卡上已有 n 个附件时，再加一个链接、一份文件。"""
    from pearnly_cowork.work import api as work

    return crowded(work, cowork_card(work, tag), n, tag, meter)


@case("cowork")
def stocktake(n, tag, meter, share=0):
    """Cowork 盘点上传。"""
    from pearnly_cowork.stocktake import desk_api

    url = stored(f"{tag}.xlsx", sheet(["product_code", "product_name", "barcode", "unit", "book_qty", "actual_qty", "warehouse"],
                                     ([f"{tag}-{i:05d}", f"สินค้า {i:05d}", f"B{tag}{i:05d}", "ชิ้น", 5, 4 + i % 3, "คลังหลัก"] for i in range(n))))
    done = through(meter, desk_api.api_create_stock_count, title=f"count {tag}", file_url=url)
    return {"rows": done.get("rows"), "counted": done.get("counted"), "problems": len(done.get("problems") or []), "error": done.get("error")}


def tax(number) -> str:
    """校验位对的 13 位税号。"""
    body = f"{number:012d}"
    return body + str((11 - sum(int(d) * (13 - i) for i, d in enumerate(body)) % 11) % 10)


@case("cowork")
def roster(n, tag, meter, share=0):
    """公司名录与客户名录导入（上限 500 行）：读表 → 预览 → 落库。"""
    from pearnly_cowork.access import scope
    from pearnly_cowork.masters import api, workspace_api

    base = int(time.time()) % 10**7 * 10**4
    header = ["company name", "tax id", "branch", "phone", "address"]
    rows = [[f"บริษัท {tag} {i:05d} จำกัด", tax(100000000000 + base + i), "00000", "021234567", f"{i} ถนนทดสอบ"] for i in range(n)]
    sent(sheet(header, rows), f"{tag}.xlsx")
    parsed = meter("parse", workspace_api.parse_workspace_import)
    meter("preview", workspace_api.preview_workspace_import, parsed["rows"])
    done = meter("commit", workspace_api.commit_workspace_import, parsed["rows"], tag)
    frappe.db.commit()
    home = scope.default_workspace()
    frappe.db.commit()
    meter("client_preview", api.preview_client_import, home, parsed["rows"])
    clients = meter("client_commit", api.commit_client_import, home, parsed["rows"])
    frappe.db.commit()
    return {"sent": n, "taken": len(parsed["rows"]), "truncated": parsed["truncated"], "created": done and done["created"],
            "clients": clients and {k: v for k, v in clients.items() if isinstance(v, int)}}


@case("cowork")
def cowork_files(n, tag, meter, share=0):
    """Cowork 录入上传与任务附件：收一份 n MB 的照片。"""
    from uuid import uuid4

    from pearnly_cowork.files import api
    from pearnly_cowork.work import api as work

    out, size = {}, 0
    for label, call in {"upload": lambda: api.upload(request_key=str(uuid4())), "work": lambda: work.attach(cowork_card(work, tag))}.items():
        content = photo(n)
        size = len(content)
        sent(content, f"{tag}.jpg")
        try:
            meter(label, call)
            frappe.db.commit()
        except Exception as error:  # noqa: BLE001
            frappe.db.rollback()
            out[label] = f"{type(error).__name__}: {error}"[:160]
    return {"mb": round(size / 1024 / 1024, 1), "refused": out}


def cowork_card(work, tag):
    board = work.boards_list()
    board = (board.get("boards") if isinstance(board, dict) else board)[0]["name"]
    from pearnly_cowork.work import service

    column = frappe.get_all(service.COLUMN, filters={"board": board}, pluck="name", limit_page_length=1)[0]
    made = work.create(f"card {tag}", column)
    frappe.db.commit()
    return made["name"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("site")
    parser.add_argument("--case", required=True, choices=sorted(CASES))
    parser.add_argument("--rows", type=int, required=True, help="行数；文件类是 MB")
    parser.add_argument("--share", type=float, default=None, help="盘点：系统里没有的物料占几成")
    parser.add_argument("--limit", type=int, default=600)
    parser.add_argument("--times", type=int, default=1)
    args = parser.parse_args()
    frappe.init(site=args.site, sites_path="/home/frappe/frappe-bench/sites")
    frappe.connect()
    product, fn = CASES[args.case]
    assert frappe.conf.get("pearnly_product") == product, f"{args.case} 要在 {product} 站点跑"
    try:
        for turn in range(args.times):
            frappe.set_user(f"admin@{product}.regression")
            tag = f"Z{int.from_bytes(os.urandom(4), "big") % 10**8:08d}"
            meter = Meter(args.limit)
            extra = {} if args.share is None else {"share": args.share}
            answer = fn(args.rows, tag, meter, **extra)
            frappe.db.commit()
            print("SCALE " + json.dumps({"case": args.case, "rows": args.rows, "turn": turn + 1, **extra, "parts": meter.parts, "result": answer},
                                        ensure_ascii=False, default=str), flush=True)
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
