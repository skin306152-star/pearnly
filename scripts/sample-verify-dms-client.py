# -*- coding: utf-8 -*-
"""DMS 业务客户端验证（A 部分）：**用假管道验纯逻辑**，不起浏览器、不连网络。

为什么先做这一半：业务客户端被设计成"不认识 Playwright"，塞个假管道就能跑。
所以那些真正容易写错的规则 —— 主档钉了 id 就不许回落、单号撞重复要顺号、
同渠道订金不许合并、员工表"空"和"取不到"必须分开 —— 都能在这里确定性验完。
真系统那一半见 `sample-verify-dms-client-real.sh`。

用法（在容器里，不需要 frappe：这批模块不 import frappe）：
    /home/frappe/frappe-bench/env/bin/python /tmp/dmscheck/verify_client.py
"""


class FakeTransport:
    """假管道：按 URL 子串分发，记录每次调用。业务客户端只认 get/post。"""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def post(self, url, data=None, files=None, timeout_ms=None):
        self.calls.append((url, dict(data or {})))
        for fragment, handler in self.routes.items():
            if fragment in url:
                body = handler(dict(data or {}))
                return Resp(200, body, (body or "").encode())
        return Resp(200, "", b"")

    def get(self, url, timeout_ms=None):
        self.calls.append((url, {}))
        return Resp(200, "", b"")


from pearnly_dms.client.transport import Resp  # noqa: E402


def main():
    import json

    from pearnly_dms.client import docno as dms_docno
    from pearnly_dms.masters import employees as dms_employees
    from pearnly_dms.contracts import payments as dms_payments
    from pearnly_dms.client.gateway import DmsClient, DmsClientError
    from pearnly_dms.contracts.models import BookingDefaults
    from pearnly_dms.contracts.models import DMSBookingPayload
    from pearnly_dms.contracts.models import ThaiIdCardPayload

    results = []

    def check(label, ok, detail=""):
        results.append((label, bool(ok), detail))
        print(("PASS " if ok else "FAIL ") + label + ((" — " + str(detail)) if detail else ""))

    def raises(fn, exc_type):
        try:
            fn()
        except exc_type as exc:
            # 把 error_code 一起带出来 —— 校验"报的是哪种错"比"报没报错"更关键
            code = getattr(exc, "error_code", "")
            return True, (("[%s] " % code) if code else "") + str(exc)[:120]
        except Exception as exc:  # noqa: BLE001
            return False, "抛的是 %s: %s" % (type(exc).__name__, str(exc)[:100])
        return False, "没抛"

    # ══ 1. 单号：顺号与撞号识别 ══════════════════════════════════════════
    check("bump_docno 保持位宽", dms_docno.bump_docno("BK2606000001") == "BK2606000002",
          dms_docno.bump_docno("BK2606000001"))
    check("bump_docno 无数字尾就补 1", dms_docno.bump_docno("BK") == "BK1")
    check("识别单号重复报错", dms_docno.is_duplicate_docno_error('err::"เลขที่ใบจอง" ซ้ำ'))
    check("别的 err 不算单号重复", not dms_docno.is_duplicate_docno_error("err::something else"))
    check("listing_docnos 只认同形号",
          dms_docno.listing_docnos("BK2606000007 BK2606000008 BK99", "BK2606", 6)
          == {"BK2606000007", "BK2606000008"})

    # ══ 2. 订金渠道映射 ══════════════════════════════════════════════════
    # 这一层只认 DMS 的**原生槽位名**；把 LINE 的自由文本拆成槽位是上一层
    # （booking_payments）的事 —— 所以下面那些 `{"src": ...}` 形态**必须被拒**。
    GOOD_TRANSFER = {
        "src_account_no": "ACC-SRC", "src_account_name": "CUSTOMER",
        "src_bank_name": "SCB", "src_bank_id": "7", "src_branch_name": "Bangkok",
        "dst_account_no": "ACC-DST", "dst_bank_name": "BBL", "dst_bank_id": "2",
        "dst_branch_name": "Rayong",
    }
    fields = dms_payments.payment_form_fields((
        {"channel": "cash", "amount": "5000.00"},
        {"channel": "transfer", "amount": "1500.5", "extra": GOOD_TRANSFER},
    ))
    check("订金合计正确", fields.get("txtearnestmoney") == "6500.50", fields.get("txtearnestmoney"))
    check("现金字段", fields.get("txtmoneycash") == "5000.00", fields.get("txtmoneycash"))
    check("转账金额字段", fields.get("txtmoneytfmon") == "1500.50", fields.get("txtmoneytfmon"))
    check("转账来源/到账逐槽位映射",
          fields.get("txtbanknametffrom") == "SCB" and fields.get("banktffromval") == "7"
          and fields.get("txtaccountnumtfmon") == "ACC-DST" and fields.get("banktfmonval") == "2",
          {k: fields.get(k) for k in
           ("txtbanknametffrom", "banktffromval", "txtaccountnumtfmon", "banktfmonval")})
    check("转账不写时间字段（线上已删：DMS 不要求）", "txttimetffrom" not in fields)

    for extra, why in (
        ({"src": "KBANK 1234567890"}, "旧形态把来源写成一句话"),
        ({"src": "-", "dst_account_no": "ACC-DST"}, "只给到账账号"),
        ({"src": "SCB"}, "只给来源银行名"),
    ):
        ok, detail = raises(lambda e=extra: dms_payments.payment_form_fields(
            ({"channel": "transfer", "amount": "1000", "extra": e},)), DmsClientError)
        check("收款不完整必须本地拦（%s）" % why,
              ok and "ERR_DMS_PAYMENT_INCOMPLETE" in detail, detail)

    for channel, extra, why in (
        ("cheque", {"cheque_no": "123", "bank_name": "SCB"}, "支票缺 bank_id"),
        ("cashier_cheque", {"cashier_no": "123", "bank_name": "SCB"}, "现金支票缺 bank_id"),
        ("card", {"card_type": "VISA", "bank_name": "SCB"}, "刷卡缺 bank_id"),
        ("other", {}, "其它渠道缺 detail"),
    ):
        ok, detail = raises(lambda c=channel, e=extra: dms_payments.payment_form_fields(
            ({"channel": c, "amount": "1000", "extra": e},)), DmsClientError)
        check("收款不完整必须本地拦（%s）" % why,
              ok and "ERR_DMS_PAYMENT_INCOMPLETE" in detail, detail)

    check("手工填来源银行名时 bank id 可以省（不伪造目录 id）",
          dms_payments.payment_form_fields(({
              "channel": "transfer", "amount": "1000",
              "extra": {**GOOD_TRANSFER, "src_bank_id": "",
                        dms_payments.MANUAL_BANK_FLAG: "1"}},)).get("banktffromval") is None)
    check("未知渠道必须报错（不许静默丢钱）",
          *raises(lambda: dms_payments.payment_form_fields(
              ({"channel": "crypto", "amount": "1"},)), ValueError))
    check("同渠道重复必须报错（不许拼成两笔）",
          *raises(lambda: dms_payments.payment_form_fields(
              ({"channel": "cash", "amount": "1"}, {"channel": "cash", "amount": "2"})), ValueError))
    check("空 payments → 空 dict（保留表单默认）", dms_payments.payment_form_fields(()) == {})

    # ══ 3. 员工表：空 vs 取不到必须分得开 ════════════════════════════════
    row = '<div data-val="337"><p>WKC99</p><p>wkuser99</p><p>สมชาย</p></div>'
    parsed = dms_employees.parse_employee_rows(row)
    check("员工行解析",
          parsed == [{"id": "337", "code": "WKC99", "login": "wkuser99", "name": "สมชาย"}],
          parsed)
    check("空 body → 读取失败（不是空名册）", dms_employees.parse_employee_rows("") is None)
    check("ndt:: 无行 → 空列表", dms_employees.parse_employee_rows("ndt::no rows") == [])
    check("有内容却解不出 → None（取数挂了，不是没人）",
          dms_employees.parse_employee_rows("<html>login page</html>") is None,
          dms_employees.parse_employee_rows("<html>login page</html>"))
    emps = [{"id": "1", "code": "wkuser99", "login": "someone_else", "name": "A"},
            {"id": "2", "code": "WKC99", "login": "wkuser99", "name": "B"}]
    check("员工匹配只比 login 列（编号撞名不算）",
          dms_employees.match_by_login(emps, "wkuser99") == emps[1],
          dms_employees.match_by_login(emps, "wkuser99"))
    check("多命中 → None（猜谁都可能记错提成）",
          dms_employees.match_by_login(emps + [emps[1]], "wkuser99") is None)

    # ══ 4. 表单解析与地址归一 ════════════════════════════════════════════
    form = (
        '<form>'
        '<input name="txtcuscode" value="C0001">'
        '<input name="txtcusname" value="">'
        '<select name="selprefix"><option value="">-- เลือก --</option>'
        '<option value="17">นาย</option></select>'
        '<input type="checkbox" name="chk1">'
        '<input type="checkbox" name="chk2" checked>'
        '<input type="submit" name="btnsave" value="save">'
        '<textarea name="txtnote">hi there</textarea>'
        '</form>'
    )
    cl = DmsClient(FakeTransport(), "https://example.test/dms/")
    d = cl._parse_form_defaults(form)
    check("表单默认值：普通 input", d.get("txtcuscode") == "C0001")
    # ⚠️ 这个行为照抄老产品：`_selected_value` 没有 selected 时取【第一个 option 的值】，
    # 而真实表单第一项通常是 `<option value="">-- เลือก --</option>` 占位 → 得到空串。
    # 所以"下拉没选"会以空串形式回到 data 里 —— 注意：**不再靠补第一项蒙混过去**，
    # 而是被 `_guard_required_selects`（= `dms_customer_geo.validate_customer_selects`）
    # 拦下来要求显式选择。见本文件第 5 节的拦截用例。
    check("表单默认值：没有 selected 时取第一项（占位为空串，照老产品行为）",
          d.get("selprefix") == "", repr(d.get("selprefix")))
    d_sel = cl._parse_form_defaults(
        '<select name="selprefix"><option value="">--</option>'
        '<option value="17" selected>นาย</option></select>')
    check("表单默认值：有 selected 就取它", d_sel.get("selprefix") == "17", d_sel.get("selprefix"))
    check("表单默认值：没勾的勾选框不写", "chk1" not in d)
    check("表单默认值：勾了的有", "chk2" in d)
    check("表单默认值：提交按钮不算数据", "btnsave" not in d)
    check("表单默认值：textarea", d.get("txtnote") == "hi there", d.get("txtnote"))
    check("地区名前缀被剥掉", cl._norm_geo("จังหวัดกรุงเทพมหานคร") == "กรุงเทพมหานคร",
          cl._norm_geo("จังหวัดกรุงเทพมหานคร"))
    opts = cl._parse_options('<option value="">--</option><option value="10">กรุงเทพ</option>')
    check("下拉选项丢掉空 value 占位", opts == [["10", "กรุงเทพ"]], opts)

    # OCR 地址必须唯一命中，不可将新表单默认项/目录第一项当成识别结果。
    from dataclasses import replace
    from pearnly_dms.contracts.models import ThaiAddress

    geo_address = ThaiAddress(province_name="สมุทรปราการ", district_name="เมืองสมุทรปราการ",
                              subdistrict_name="ปากน้ำ", zipcode="10270")
    geo_form = ('<select name="selprovinces"><option value="9" selected>กรุงเทพมหานคร</option>'
                '<option value="2">จังหวัด สมุทรปราการ</option></select>')
    geo_routes = {
        "listdistricts.php": lambda data: '<option value="51">อำเภอ เมืองสมุทรปราการ</option>',
        "listsubdistricts.php": lambda data: '<option value="158">ท้ายบ้าน</option><option value="155">ตำบล ปากน้ำ</option>',
        "listzipcodes.php": lambda data: '<option value="115">10280</option><option value="116">10270</option>',
    }
    geo_transport = FakeTransport(geo_routes)
    geo_client = DmsClient(geo_transport, "https://example.test/dms/")
    resolved = geo_client._resolve_address_geo(geo_address, geo_form)
    geo_ids = ("province_id", "district_id", "subdistrict_id", "zipcode_id")
    check("四级地址唯一命中，不继承表单默认值", tuple(getattr(resolved, k) for k in geo_ids)
          == ("2", "51", "155", "116"))
    check("地址正规前缀/首尾空白可精确匹配",
          geo_client._match_geo([["155", "  ต.\u00a0ปากน้ำ  "]], "ปากน้ำ") == "155")
    check("泰文等价Unicode写法可精确匹配",
          geo_client._match_geo([["155", "ปากน้ำ"]], "ปากน้\u0e4dา") == "155")
    check("规范名相同但ID不唯一必须留空",
          geo_client._match_geo([["155", "ปากน้ำ"], ["999", "ตำบล ปากน้ำ"]], "ปากน้ำ") == "")
    check("同一个ID重复不产生伪歧义",
          geo_client._match_geo([["155", "ปากน้ำ"], ["155", "ตำบล ปากน้ำ"]], "ปากน้ำ") == "155")
    # 泰国身份证正面常常不印邮编：本街道只有一个邮编时**确定性补齐**（线上基准
    # `services/erp/mrerp_dms_client_forms.py` 的同一条注释）。少了它，拍完身份证
    # 会因为邮编为空被写入守卫拦下，操作员被迫进编辑页手动挑邮编。
    one_zip = {"listdistricts.php": lambda data: '<option value="51">เมืองสมุทรปราการ</option>',
               "listsubdistricts.php": lambda data: '<option value="155">ปากน้ำ</option>',
               "listzipcodes.php": lambda data: '<option value="116">10270</option>'}
    resolved_one = DmsClient(FakeTransport(one_zip), "https://example.test/dms/")._resolve_address_geo(
        replace(geo_address, zipcode=""), geo_form)
    check("身份证没印邮编、本街道只有一个邮编 → 补齐",
          (resolved_one.subdistrict_id, resolved_one.zipcode_id) == ("155", "116"),
          (resolved_one.subdistrict_id, resolved_one.zipcode_id))
    check("本街道有两个邮编时不补齐（留空让用户选）",
          geo_client._resolve_address_geo(replace(geo_address, zipcode=""), geo_form).zipcode_id == "",
          geo_client._resolve_address_geo(replace(geo_address, zipcode=""), geo_form).zipcode_id)
    check("街道名对不上时连邮编也不补",
          DmsClient(FakeTransport(one_zip), "https://example.test/dms/")._resolve_address_geo(
              replace(geo_address, zipcode="", subdistrict_name="NOT-IN-CATALOG"), geo_form).zipcode_id == "")
    for index, name_key in enumerate(("province_name", "district_name", "subdistrict_name", "zipcode")):
        for missing in ("", "NOT-IN-CATALOG"):
            geo_transport.calls.clear()
            # 输入可能携带旧id；只认可本次按名称实时解析到的前缀链。
            incoming = replace(geo_address, **{k: "stale" for k in geo_ids}, **{name_key: missing})
            result = geo_client._resolve_address_geo(incoming, geo_form)
            check("地址%s=%r时本级及子级均留空" % (name_key, missing),
                  not any(getattr(result, k) for k in geo_ids[index:]))
            check("地址%s=%r时不查询无父级目录" % (name_key, missing),
                  len(geo_transport.calls) == index)
    missing_form = geo_client._resolve_address_geo(replace(geo_address, province_id="stale"), "")
    check("缺省目录不能保留传入旧ID", not any(getattr(missing_form, k) for k in geo_ids))
    for index, route in enumerate((None, "listdistricts.php", "listsubdistricts.php", "listzipcodes.php")):
        for label, options in (("空目录", '<option value="">--</option>'),
                               ("重复名字", '<option value="first">{name}</option><option value="second">{name}</option>')):
            name = (geo_address.province_name, geo_address.district_name,
                    geo_address.subdistrict_name, geo_address.zipcode)[index]
            body = options.format(name=name)
            routes = {**geo_routes, **({route: lambda data, body=body: body} if route else {})}
            transport = FakeTransport(routes)
            result = DmsClient(transport, "https://example.test/dms/")._resolve_address_geo(
                geo_address, geo_form if route else '<select name="selprovinces">' + body + '</select>')
            check("第%d级%s不猜ID/不查询下级" % (index + 1, label),
                  not any(getattr(result, k) for k in geo_ids[index:]) and len(transport.calls) == index)
    # 2026-09-24 合成003真实目录：区51中没有ปากน้ำ，第一项158为ท้ายบ้าน。
    real_directory = FakeTransport({**geo_routes,
        "listsubdistricts.php": lambda data: '<option value="158">ท้ายบ้าน</option><option value="155">เทศบาลนครสมุทรปราการ</option>'})
    no_alias = DmsClient(real_directory, "https://example.test/dms/")._resolve_address_geo(geo_address, geo_form)
    check("目录不存在ปากน้ำ时不选ท้ายบ้าน/不猜市政府别名", no_alias.subdistrict_id == "" and no_alias.zipcode_id == "")
    check("镇未命中不得继续查第一项镇的邮编", not any("listzipcodes" in u for u, _ in real_directory.calls))
    rows_body = (
        '<div data-val="651" onclick="ctllistdata(this)"><div class="detaildata">'
        '<div><p>C0001</p><p>สมชาย</p></div>'
        '<div><p>1000000730317</p></div></div><div class="statuscf"></div></div>'
    )
    parsed_rows = cl._parse_customer_rows(rows_body)
    check("客户搜索结果解析",
          bool(parsed_rows) and parsed_rows[0]["customer_id"] == "651"
          and parsed_rows[0]["people_id"] == "1000000730317",
          parsed_rows)

    # ══ 5. 主档：钉了 id 就不许回落（这条最贵） ══════════════════════════
    masters = FakeTransport(routes={
        "car/component/showdata.php": lambda data: '<div onclick="ctllistdata(this);" data-val="7"><p>-</p></div>',
        "drfcbc/component/bshsd.php": lambda data: json.dumps(
            [["7", "CAMRY", "Camry", "0", "Toyota"]] if data.get("elemname") == "txtcar"
            else [["3", "ADV1", "Sales One", "0812345678"]] if data.get("elemname") == "txtusers"
            else []
        ),
    })
    cl2 = DmsClient(masters, "https://example.test/dms/")
    ref = cl2._ref_from_default("txtcar", "7", "", "")
    check("钉了 id → 取到那一行", ref.id == "7" and ref.name == "Camry", ref)
    ok, detail = raises(lambda: cl2._ref_from_default("txtcar", "999", "", ""), DmsClientError)
    check("钉的 id 不在主档 → 报错，绝不悄悄回落首行", ok, detail)
    check("报错码是 UNMATCHED（重试没意义）", "ERR_DMS_MASTER_UNMATCHED" in detail, detail)
    ok, detail = raises(lambda: cl2._advisor_ref_strict(BookingDefaults()), DmsClientError)
    check("顾问没钉死 → 报错（不能把提成记到别人头上）", ok, detail)

    # 主档翻页：满页继续翻，短页收尾
    def paged_rows(data):
        amt = int(data.get("bshsdamt", 200))
        page = int(data.get("bshsdcurrpage", 1))
        start = 1 + (page - 1) * amt
        stop = min(1 + page * amt, 251)
        return json.dumps([["%d" % i, "C%d" % i, "N%d" % i] for i in range(start, stop)])

    def native_models(data):
        start = 1 + (int(data["sdtpage"]) - 1) * int(data["sdtamt"])
        stop = min(start + int(data["sdtamt"]), 251)
        return "".join('<div onclick="ctllistdata(this);" data-val="%s"><p>-</p></div>' % i
                       for i in range(start, stop))

    paged = FakeTransport(routes={"drfcbc/component/bshsd.php": paged_rows,
                                  "car/component/showdata.php": native_models})
    cl3 = DmsClient(paged, "https://example.test/dms/")
    allrows = cl3._bshsd_all("txtcar", page_size=200)
    check("主档翻页取全（250 行要翻两页）",
          allrows is not None and len(allrows) == 250, len(allrows) if allrows else allrows)
    check("翻页只用 2 次请求",
          sum(1 for u, _ in paged.calls if "bshsd.php" in u) == 2,
          sum(1 for u, _ in paged.calls if "bshsd.php" in u))

    broken = FakeTransport(routes={"drfcbc/component/bshsd.php": lambda data: "<html>error</html>"})
    cl4 = DmsClient(broken, "https://example.test/dms/")
    check("主档取数失败 → None（不能当成名册里没这个人）",
          cl4._bshsd_all("txtcar") is None, cl4._bshsd_all("txtcar"))

    # ══ 6. 建档：碰撞重新确认 / 写库后必须回读复核 ══════════════════════════
    state = {"name": "", "people_id": "1000000730317", "tax_id": "1000000730317"}

    # 新建表单**自带一组默认地址**（P1/D1/S1/Z1）：不清掉，客户就会带着一个
    # 没人选过的地址被存进 DMS。这里就用这组默认值当陷阱。
    def cus_form(data):
        nm = state["name"] if data.get("status") == "e" else ""
        page = ('<form><input name="txtcuscode" value="C0002">'
                '<input name="txtcusname" value="%s">'
                '<input name="txtpeopleid" value="%s"><input name="txttaxid" value="%s">'
                '<select name="selprefix"><option value="17">นาย</option></select>'
                # 表单带「全量选项」+ 一组「预选默认值」——真实表单就是这样，
                # 坑在预选的那组：不清掉就会被当成客户自己填的地址。
                '<select name="selprovinces">'
                '<option value="P1" selected>กทม</option>'
                '<option value="P9">เชียงใหม่</option></select>'
                '<select name="seldistricts">'
                '<option value="D1" selected>เขต 1</option>'
                '<option value="D9">เขต 9</option></select>'
                '<select name="selsubdistricts">'
                '<option value="S1" selected>แขวง 1</option>'
                '<option value="S9">แขวง 9</option></select>'
                '<select name="selzipcodes">'
                '<option value="Z1" selected>10100</option>'
                '<option value="Z9">10900</option></select>'
                '</form>' % (nm, state["people_id"], state["tax_id"]))
        if state.get("saved") and data.get("status") == "e":
            for old, new in (("P1", "P9"), ("D1", "D9"), ("S1", "S9"), ("Z1", "Z9")):
                page = page.replace('value="' + old + '" selected', 'value="' + old + '"')
                page = page.replace('value="' + new + '"', 'value="' + new + '" selected')
        return page

    # 实时级联：请求哪个父级就只认那个父级下的子项（对不上要能拦下来）
    CHILD_ROUTES = {
        "cus/component/listdistricts.php": {"P9": ("D9", "เขต 9")},
        "cus/component/listsubdistricts.php": {"D9": ("S9", "แขวง 9")},
        "cus/component/listzipcodes.php": {"S9": ("Z9", "10900")},
    }

    def _child_routes():
        out = {}
        for path, by_parent in CHILD_ROUTES.items():
            parent = {"listdistricts.php": "selprovinces",
                      "listsubdistricts.php": "seldistricts",
                      "listzipcodes.php": "selsubdistricts"}[path.split("/")[-1]]

            def handler(data, by_parent=by_parent, parent=parent):
                hit = by_parent.get(str(data.get(parent) or ""))
                return ('<option value="%s">%s</option>' % hit) if hit else ""

            out[path] = handler
        return out

    # 面板选好的地址（P9/D9/S9/Z9）—— 与表单自带的 P1/D1/S1/Z1 不同，
    # 存下去的是哪个，一眼能看出来。
    GOOD_ADDR = {"": {"province_id": "P9", "district_id": "D9",
                      "subdistrict_id": "S9", "zipcode_id": "Z9"}}
    GOOD_FIELDS = {"people_id": "1000000730317", "name": "สมชาย ใจดี", "prefix_id": "17"}

    saves = FakeTransport(routes={
        "cus/form.php": cus_form,
        "cus/component/showdata.php": lambda data: (
            '<div data-val="777" onclick="ctllistdata">x</div>'
            if "1000000730317" in (data.get("sd") or "") else "ndt::"),
        "cus/new.php": lambda data: (state.update(name=data.get("txtcusname", "")), "")[1],
        "cus/edit.php": lambda data: (state.update(name=data.get("txtcusname", ""),
            people_id=data.get("txtpeopleid", ""), tax_id=data.get("txttaxid", ""), saved=True), "")[1],
        **_child_routes(),
    })
    cl5 = DmsClient(saves, "https://example.test/dms/")
    blocked, detail = raises(lambda: cl5.save_customer(
        fields=GOOD_FIELDS, mode="create", addresses=GOOD_ADDR), DmsClientError)
    check("create 时发现已存在 → 重新确认而非自动覆盖", blocked, detail)
    check("碰撞确认前没有 new/edit 写请求",
          not any(u.endswith(("cus/new.php", "cus/edit.php")) for u, _ in saves.calls),
          [u.split("/dms/")[-1] for u, _ in saves.calls])
    baseline = cl5.read_customer("777")
    cid, converted = cl5.save_customer(fields=GOOD_FIELDS, mode="overwrite", customer_id="777",
                                       addresses=GOOD_ADDR, baseline=baseline)
    check("用户重新确认后才写指定客户", cid == "777" and not converted, cid)

    # 面板选的地址要盖过表单自带默认值（这次转覆盖，走 edit.php）。
    # 取"真正提交那次"——保存后还有一次复核重读表单，别把那次当提交。
    posted = dict(next(d for u, d in saves.calls
                       if "cus/new.php" in u or "cus/edit.php" in u))
    check("存下去的是面板选的地址（不是表单自带的 P1/D1/S1/Z1）",
          posted.get("selprovinces") == "P9" and posted.get("selzipcodes") == "Z9",
          {k: posted.get(k) for k in ("selprovinces", "seldistricts",
                                      "selsubdistricts", "selzipcodes")})

    # 规则 1 直接验：新建前必须把表单自带的默认值清空（否则没选地址的客户
    # 会带着 P1/D1/S1/Z1 被存进 DMS），而且**只清下拉、别动别的东西**。
    from pearnly_dms.intake import customer_geo as geo  # noqa: E402

    defaults = {"selprefix": "17", "selprovinces": "P1", "seldistricts": "D1",
                "selsubdistricts": "S1", "selzipcodes": "Z1",
                "selprovinces_ct": "P1", "txtcusname": "x", "txtpeopleid": "1"}
    geo.clear_customer_select_defaults(defaults)
    check("新建前清掉表单自带的地址默认值（含 _ct/_sd 各套）",
          not any(defaults[k] for k in ("selprefix", "selprovinces", "seldistricts",
                                        "selsubdistricts", "selzipcodes", "selprovinces_ct")),
          {k: v for k, v in defaults.items() if v})
    check("清默认值时不动客户姓名/证号", 
          defaults["txtcusname"] == "x" and defaults["txtpeopleid"] == "1")

    def _save_with(fields, addresses=None):
        t = FakeTransport(routes={
            "cus/form.php": cus_form,
            "cus/component/showdata.php": lambda data: "ndt::",
            "cus/new.php": lambda data: "",
            **_child_routes(),
        })
        cl = DmsClient(t, "https://example.test/dms/")
        return raises(lambda: cl.save_customer(
            fields=fields, mode="create", addresses=addresses), DmsClientError), t

    bad_prefix, _ = _save_with({**GOOD_FIELDS, "prefix_id": "999"}, GOOD_ADDR)
    check("称谓不在名册里 → 拦（不猜）", bad_prefix[0] and "ERR_DMS_MASTER_UNMATCHED" in bad_prefix[1],
          bad_prefix[1])
    no_prefix, prefix_transport = _save_with({**GOOD_FIELDS, "prefix_id": ""}, GOOD_ADDR)
    check("称谓没选 → 拦且不外推（报缺称谓）",
          no_prefix[0] and "ERR_DMS_PREFIX_MISSING" in no_prefix[1]
          and not any(u.endswith(("cus/new.php", "cus/edit.php")) for u, _ in prefix_transport.calls),
          no_prefix[1])
    bad_prov, _ = _save_with(GOOD_FIELDS, {"": {**GOOD_ADDR[""], "province_id": "PX"}})
    check("省不在实时名册里 → 拦", bad_prov[0], bad_prov[1])
    bad_child, _ = _save_with(GOOD_FIELDS,
                              {"": {**GOOD_ADDR[""], "district_id": "D1"}})
    check("县不属于所选省 → 拦（父级链对不上）", bad_child[0], bad_child[1])
    for key in geo_ids:
        rejected, transport = _save_with(GOOD_FIELDS, {"": {**GOOD_ADDR[""], key: ""}})
        check("缺少%s保存拒绝且不外推（报缺地址，不报已不在主档）" % key,
              rejected[0] and "ERR_DMS_ADDRESS_INCOMPLETE" in rejected[1]
              and not any(u.endswith(("cus/new.php", "cus/edit.php")) for u, _ in transport.calls),
              rejected[1])

    noread = FakeTransport(routes={
        "cus/form.php": cus_form,
        "cus/component/showdata.php": lambda data: "ndt::",
        "cus/new.php": lambda data: "",
        **_child_routes(),
    })
    cl6 = DmsClient(noread, "https://example.test/dms/")
    ok, detail = raises(lambda: cl6.save_customer(
        fields=GOOD_FIELDS, mode="create", addresses=GOOD_ADDR), DmsClientError)
    check("create 成功码但搜不到 → 报错（PHP 200 不算写库成功）", ok, detail)
    check("未找到回读的场景确实执行过新建（不是提前解析失败）",
          any(u.endswith("cus/new.php") for u, _ in noread.calls))

    # ══ 7. 附件：回读校验必须能发现"没真挂上" ════════════════════════════
    book_form = ('<form><input name="stsel" value="e"><input name="idsel" value="901">'
                 '<input name="txtdocno" value="BK2606000001">'
                 '<input name="fulcurrname1" value="old.png"></form>')
    att = FakeTransport(routes={
        "drfcbc/form.php": lambda data: book_form,
        "drfcbc/edit.php": lambda data: "",
    })
    cl7 = DmsClient(att, "https://example.test/dms/")
    r = cl7.attach_booking_files(booking_id="901", files=[
        {"display_name": "id.jpg", "filename": "id.jpg",
         "content_type": "image/jpeg", "content": b"x"},
    ])
    check("附件回读校验能发现没挂上", r["ok"] is False and r["attached"] == 0, r)

    # ══ 8. 原生取号状态机 + 订车表单字段（线上 2026-09-13 修复的根因）══════
    from pearnly_dms.booking.booking_org import BookingOrganization

    CFG = '[16,1,"BK",6,1]'
    DETAIL = '[27,1,"BK000002609000001"]'
    st = dms_docno.autonum_state(CFG, DETAIL)
    check("取号状态：前缀/完整号/位宽/隐藏字段都对",
          (st.prefix, st.docno, st.digits, st.idautonumdetail, st.nextautonum)
          == ("BK", "BK000002609000001", 6, "27", 1),
          (st.prefix, st.docno, st.digits, st.idautonumdetail, st.nextautonum))
    check("数字主体 = 完整号去掉精确前缀", st.body == "000002609000001", st.body)
    moved = st.with_docno("BK000002609000005")
    check("换号把 natn 同量前移（不发散）", moved.nextautonum == 5 and moved.docno.endswith("000005"),
          (moved.docno, moved.nextautonum))
    # natn 已经贴地（0）还往回挪尾号 → 拒绝，不写出一个负数计数器
    grounded = dms_docno.DMSBookingAutonumState(
        prefix="BK", docno="BK000002609000001", digits=6, idautonumdetail="27", nextautonum=0)
    check("natn 会变成负数 → 直接拒（不写出坏的计数器）",
          raises(lambda: grounded.with_docno("BK000002609000000"), ValueError)[0])
    for bad, why in (("[16,1]", "字段不足"),
                     ('[16,0,"BK",6,1]', "自动编号没开"),
                     ('[16,1,"",6,1]', "前缀为空"),
                     ('[16,1,"BK",0,1]', "位宽非正"),
                     ('[16,1,"BK","x",1]', "位宽不是整数")):
        check("取号协议不合 → fail closed（%s）" % why,
              raises(lambda b=bad: dms_docno.autonum_state(b, DETAIL), ValueError)[0])
    for bad, why in (('[27,1,"XX000002609000001"]', "号不以配置前缀开头"),
                     ('[27,1,"BK0000026090000A1"]', "尾号不是数字"),
                     ('["",1,"BK000002609000001"]', "缺 idatndt"),
                     ('[27,-1,"BK000002609000001"]', "natn 为负"),
                     ('[27,1]', "detail 字段不足")):
        check("取号明细不合 → fail closed（%s）" % why,
              raises(lambda b=bad: dms_docno.autonum_state(CFG, b), ValueError)[0])

    class _Cells:
        def __init__(self, body):
            self.body = body

        def post(self, url, data=None, files=None, timeout_ms=None):
            return Resp(200, self.body, b"")

        def get(self, url, timeout_ms=None):
            return Resp(200, "", b"")

    listing = "BK000002609000001 BK000002609000003"
    scan = dms_docno.scan_unoccupied_docno("BK000002609000002", 6, lambda p, b: listing)
    check("未占号扫描：从现有最大流水之后取（绕过失步的计数器）",
          (scan.docno, scan.delta) == ("BK000002609000004", 2), (scan.docno, scan.delta))
    scan = dms_docno.scan_unoccupied_docno("BK000002609000009", 6, lambda p, b: listing)
    check("候选号本来就靠后 → 不动它（delta=0）",
          (scan.docno, scan.delta) == ("BK000002609000009", 0), (scan.docno, scan.delta))

    def _boom(p, b):
        raise TimeoutError("listing down")

    scan = dms_docno.scan_unoccupied_docno("BK000002609000002", 6, _boom)
    check("列表取数失败 → 原样返回候选号（不为顺号去猜）",
          (scan.docno, scan.delta) == ("BK000002609000002", 0), (scan.docno, scan.delta))

    # 提交体：前缀栏 + 数字主体 + 两个隐藏字段；回读体带完整号
    cl_po = DmsClient(FakeTransport(), "https://example.test/dms/")
    w = cl_po._booking_write_payload({"stsel": "n"}, st)
    check("提交体：前缀栏 + 数字主体 + idatndt/natn 隐藏字段",
          w["txtprefixautonum"] == "BK" and w["txtdocno"] == "000002609000001"
          and w["idatndt"] == "27" and w["natn"] == "1",
          {k: w.get(k) for k in ("txtprefixautonum", "txtdocno", "idatndt", "natn")})
    check("提交体**不**把完整号塞进 txtdocno（否则前缀栏空、计数器不推进）",
          w["txtdocno"] != st.docno, w["txtdocno"])
    rbw = cl_po._booking_readback_payload({"stsel": "n"}, st)
    check("回读体用**完整号**比对（用纯数字主体会把正确的单判成不一致）",
          rbw["txtdocno"] == st.docno and rbw["txtprefixautonum"] == "BK", rbw)

    # 订车表单字段：顾问电话缺失必须拦（旧版填 "." = 编一个不存在的电话）
    def _ref(i, nm, extra=()):
        from pearnly_dms.contracts.models import DMSMasterRef

        return DMSMasterRef(id=i, code=i, name=nm, extra=extra)

    org = BookingOrganization(branch=_ref("1", "กทม"), team=_ref("2", "ทีม 1"),
                              form_fields=(("branch_bookval", "1"), ("txtbranch_sell", "กทม")))
    card = ThaiIdCardPayload(people_id="100007303170", first_name="สมชาย", last_name="",
                             birthday_be="01/01/2530")
    base_payload = dict(
        doc_date_be="18/09/2569", delivery_date_be="08/10/2569",
        car=_ref("3", "Camry", ("",) * 10 + ("2026",)), paint=_ref("P1", "ขาว"), place_book=_ref("B1", "店 1"),
        term_sale=_ref("T1", "现金"), branch=org.branch, team=org.team,
        regis_behalf=_ref("R1", "自己"), organization_fields=org.form_fields,
    )
    good = DMSBookingPayload(advisor=_ref("7", "สมชาย", ("0812345678",)), **base_payload)
    data = {}
    cl_po._apply_booking_form_fields(data, customer_id="77", booking=good, card=card)
    check("顾问电话进 txtuserstel", data.get("txtuserstel") == "0812345678", data.get("txtuserstel"))
    check("组织字段整包进表单（两侧分店/组）",
          data.get("branch_bookval") == "1" and data.get("txtbranch_sell") == "กทม",
          {k: data.get(k) for k in ("branch_bookval", "txtbranch_sell")})
    nophone = DMSBookingPayload(advisor=_ref("7", "สมชาย", ()), **base_payload)
    ok, detail = raises(lambda: cl_po._apply_booking_form_fields(
        {}, customer_id="77", booking=nophone, card=card), DmsClientError)
    check("顾问没有电话 → 拦（不许编一个电话推进业务单据）",
          ok and "ERR_DMS_ADVISOR_UNMATCHED" in detail, detail)
    # 生产年份：车型主档有就用主档的；没有用员工在 LINE 填的；两者都没有不发出去（DMS 原生表单为空就拦）
    check("生产年份取车型主档", data.get("txtmanuyear") == "2026", data.get("txtmanuyear"))
    # 主档有年份、会话里又残留员工填的另一个年份（2026-12-11 ris URD10 填 2027）：以主档为准
    both = DMSBookingPayload(advisor=_ref("7", "สมชาย", ("0812345678",)), **base_payload, manuyear="2027")
    data_both = {}
    cl_po._apply_booking_form_fields(data_both, customer_id="77", booking=both, card=card)
    check("主档与员工填的不一致 → 以主档为准", data_both.get("txtmanuyear") == "2026", data_both.get("txtmanuyear"))
    no_year_car = _ref("3", "Camry", ("",) * 11)
    typed = DMSBookingPayload(advisor=_ref("7", "สมชาย", ("0812345678",)),
                              **{**base_payload, "car": no_year_car}, manuyear="2025")
    data = {}
    cl_po._apply_booking_form_fields(data, customer_id="77", booking=typed, card=card)
    check("车型主档没年份 → 用员工填的", data.get("txtmanuyear") == "2025", data.get("txtmanuyear"))
    none = DMSBookingPayload(advisor=_ref("7", "สมชาย", ("0812345678",)), **{**base_payload, "car": no_year_car})
    ok, detail = raises(lambda: cl_po._apply_booking_form_fields(
        {}, customer_id="77", booking=none, card=card), DmsClientError)
    check("两者都没有 → 不推给 DMS", ok and "ERR_DMS_MASTER_UNMATCHED" in detail, detail)

    failed = [x for x in results if not x[1]]
    print("")
    print("合计: 通过 %d / 失败 %d" % (len(results) - len(failed), len(failed)))
    print("RESULT: %s" % ("ALL PASS" if not failed else "FAIL"))


if __name__ == "__main__":
    main()
