# -*- coding: utf-8 -*-
"""载荷版本协商(与云端后端严格对齐,字段名一字不差)。

后端将来改 payload 结构会带 `payload_version` 递增;本机声明的支持集
`SUPPORTED_PAYLOAD_VERSIONS` 落后于云端新版号时,任务必须诚实失败
(见 worker._handle_dbf_task),绝不按旧逻辑瞎写出错账 —— 静默错账是最大罪。

`payload_version` 缺失视同 1(兼容后端尚未升级期间下发的旧载荷)。
"""

from __future__ import annotations

from typing import Optional

# 2:明细行可带 `code`(复核时选定的 Express 存货,按码落账、码不在就报错)、单头可带 `depcod`(部门码)。
# 旧版小助手会静默忽略这两个键(按品名新建存货、部门留空),所以带了它们的载荷盖 2,旧版诚实拒收。
# 3:POS 导出的日汇总票带 `pos` 块(自编单号、票号起止写进销项税摘要、每种非现金付款方式同一次写入一张日记账凭证
# 「借 收款科目 / 贷 现金」)。旧版小助手会把它当普通现销写、漏掉凭证,所以盖 3,旧版诚实拒收。
# 4:明细行 / 表头可带 `loccod`(Express 仓库码,行上的优先,表头是行的默认):库存行写进那个仓并维护各仓结存 STLOC,
# 仓库码不在这套账的仓库代码表里整单失败(ERR_LOCATION,不回落主仓)。旧版会静默写主仓,所以带了它的载荷盖 4。
# 没带 loccod 的载荷与以前逐字节相同(见 stock_location)。
# 6:库存单(``direction = stock``,单别 OU 领用 / JU 调整 / TK 盘点;出入库第一期 B 段,dbf_stock)。旧版不认这个方向,会把它当
# 进项写,所以盖 6,旧版诚实拒收、派单只交给报过支持 6 的电脑。
# 7:明细行可带来源（ERP）自己的包装单位换算率 ``factor``,且包装单位按 Express 主档的系数照原生记法写(TQUCOD / TFACTOR /
# XTRNQTY = 数量 × 系数,stock_units)。旧版按 1 写,所以带 factor 的载荷盖 7,旧版诚实拒收。
# 8:作废 ERP 写进去的库存单(``direction = stock``、``action = void``,照 Express 原生作废原单;dbf_void)。旧版会把它当一张新的
# 库存单写,所以盖 8,旧版诚实拒收。
# 9:销项表头可带 ``vat_fields``(ISVAT 金额栏 → 金额,来源按自己的规则算好,例如混有免税商品的现销日汇总 AMT01 只记应税部分;
# ERP 收银日汇总,主会话 10-26)。旧版按整张税前写 AMT01,所以带它的载荷盖 9,旧版诚实拒收。
# 10:收银退货单 SR(销项 ``doctype = SR`` 带 ``refund`` 块:退现金 CNTYP 3、货回仓 RETSTK Y、挂原 HS;ERP B3b,dbf_refund)。
# 旧版不认 SR(单别校验拒收或当现销写成销售),所以盖 10,旧版诚实拒收、派单只交给报过支持 10 的电脑。
# 11:明细可带免税行标记 ``vat_exempt``(VATCOD '0'、单头 AMTRAT0,整张免税照样写销项税记录;实录第 10 条),退货块可带 ``cross_year``
# (原单在上一年度的账套,明细挂 AVGPR 按平均成本回冲;B3b 实录点 ②)。旧版免税行照应税写、跨年的报找不到原单,所以盖 11,旧版诚实拒收。
# 12:整单免税的进货单(全是免税行、带 `vat_fields` AMTRAT0 全额):照原生主流价格类型 1 / 2、单头记免税额、不写进项税记录(主会话 10-29)。
# 旧版进货按「税额 > 0」才算有税,写成 FLGVAT 0,所以盖 12,旧版诚实拒收。
# 13:进货单可带人选的服务品进项税口径 ``srv_vattyp``(1 / 2;这本账套的历史定不了时用,`service_vat`,10-29)。旧版不认这个键、
# 恒写 1,所以盖 13,旧版诚实拒收。
# 14:仓间调拨 RL(``direction = stock``、``doctype = RL``,单头 ``loccod`` 调出 / ``to_loccod`` 调入;作废 RL 同号,dbf_transfer / dbf_void;
# ERP 多仓闭环 P2)。旧版把 RL 当未知单别拒收或当领用写,所以盖 14,旧版诚实拒收、派单只交给报过支持 14 的电脑。
# 15:库存单 / 调拨的明细可带 ``new_ok``(Express 里没有、人在 ERP 里选了新建的商品;多仓闭环 P3x):写前备份里建 0 余额存货再写
# (dbf_stock.create_new_items,与采购 / 销售同一个建档)。旧版认不出就整单停 STOCK_ITEM_NOT_FOUND,所以盖 15,旧版诚实拒收。
# 16：代录 Express（``entry_mode = operator``，评估 docs/work/2026-10-26-express-operator-product-评估.md）：同一份载荷不直写 DBF，
# 交给代录在 Express 界面里一张张录，带 ``operator.batch``（批次号、第几张 / 共几张、开始时刻）与 ``operator.vat_included``。
# 旧版会把它当直写写进 DBF（入口分开的口径就破了），所以盖 16，旧版诚实拒收、派单只交给报过支持 16 的电脑。
# 17：明细行可带按台号码 ``remarks``（来源拼好的说明，每条 ≤ 50 字节）：写进 Express 单据附加说明 ARTRNRM，挂在那一行下面
# （dbf_remarks，评估 docs/work/2026-11-02-vehicle-artrnrm-评估.md）。旧版不认这个键、税票上没有车号，所以盖 17，旧版诚实拒收。
# 18：代录到 Express 以外的目标（``operator.target``，ADR-026；评估 docs/work/2026-11-02-mrerp-operator-and-erp-company-评估.md），
# 第一个是 MR.ERP 网页（``mrerp``）。旧版会把它当代录 Express 去开 Express、找账套，所以盖 18，旧版诚实拒收；派单只交给心跳
# ``operator_targets`` 报了这个目标的电脑。本版认得这个载荷，宿主按目标装配，还不会录的目标按「不支持」回执、不碰任何账本。
# 19：采购 / 销售明细库存行与非库存行同在一张单（混行；ERP 按行选入库 / 只记账，评估 docs/work/2026-11-06-erp-line-item-stock-choice-评估.md）：
# 照载荷顺序分段写，每行 STCRD.SEQNUM 是它在整张单里的行号，只有库存行动库存与成本（purchase_lines / dbf_sales，`dbf_detail.runs`）。
# 旧版整单拒收「混合库存+非库存明细行」，所以盖 19，派单只交给报过支持 19 的电脑。
# 20：收款单 RE（``direction = receipt``，收款员在 LINE / CC 录的收款，dbf_receipt；评估 docs/work/2026-11-11-collection-receipt-assessment.md）：
# 勾的发票各收多少、现金与各收款方式（Express 收款类型的前缀）。旧版不认这个方向，会把它当进项写，所以盖 20，旧版诚实拒收、
# 派单只交给报过支持 20 的电脑。
# 21：引导录入（CC 对话里过了引导卡的单，评估 docs/work/2026-11-12-cc-guided-entry-express-coverage.md 第 8 节；``guided``）：表头 ``guided`` /
# ``due_date_be`` / ``cash_account``、明细行 ``unit_code`` / ``acccod`` / ``stkgrp`` / ``cost_choice`` / ``cost`` / ``negallow``、
# 对方块 ``type`` / ``payterm``。旧版不认这些键（到期日照对方档、现销一律借现金、新物料取众数），所以带了任一新键的载荷盖 21，
# 旧版诚实拒收；版本 ≤ 20 的载荷不读这些键，与以前逐字节相同。
# 22：库存单选簿（docs/work/2026-11-18-stock-express-parity-评估.md 4.4 / 4.5；``book``）：出库按用途写 OU / ZZ / XS / PD 哪一簿、调增写 JU 或 PI，
# 都是同一 DOCTYP 下的另一前缀。旧版不认 ``book``（会照单别写进 OU / JU），所以带了它的载荷盖 22，旧版诚实拒收。
# 23：收款单 RE 带抵减单（``offsets``：减项 RECTYP 5 / 定金 RECTYP 0，从合计里扣；净额 0 的不写凭证；评估
# docs/work/2026-11-28-credit-note-assessment.md）。旧版不认 ``offsets``（会只写发票、按发票合计写，金额与原生不符），所以带了它的
# 收款载荷盖 23，旧版诚实拒收；不带抵减单的收款照旧 20。抵减大于发票（净额 < 0）只退现金（``cash`` 为负，原生 RE0000034）。
# 25：库存单（OU / JU / PI / TK / RL）里人选了新建的存货行可带「允许负库存」``negallow``（空 / Y / N，12-17，评估
# docs/work/2026-12-17-allow-negative-stock.md）。旧版不认（会照账套留空建档），所以带了它的库存载荷盖 25，旧版诚实拒收。
# 26（25 归允许负库存 ``negallow``，库存单用）：销售服务行带「人怎么定的物料」（``item_choice``：``code`` 选了已有的、码在 ``code``；``name`` 账套里同名那件；``new`` 选了新建；
# 12-18 用户定「非库存行对不上改出题」，dbf_detail.chosen_service_item）。旧版不认、照名找不到就按票面品名新建服务品，所以带了它的销售载荷盖 26，
# 旧版诚实拒收；不带的照旧按名找 / 建。
# 27：代录单（``entry_mode = operator``）带到期日 ``due_date_be``（12-22；与直写同一个键、同一份值）：在「เครดิต」格填「到期日 − 单据日」的天数。
# 旧版代录不收这个键、整单拒收，所以盖 27，派单只交给报过支持 27 的电脑；直写带它照旧盖 21。
SUPPORTED_PAYLOAD_VERSIONS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32})
OPERATOR_PAYLOAD_VERSION = 16
REMARKS_PAYLOAD_VERSION = 17
MRERP_OPERATOR_PAYLOAD_VERSION = 18
MIXED_LINES_PAYLOAD_VERSION = 19
RECEIPT_PAYLOAD_VERSION = 20
GUIDED_PAYLOAD_VERSION = 21
STOCK_BOOK_PAYLOAD_VERSION = 22
RECEIPT_OFFSETS_PAYLOAD_VERSION = 23
# 24:进项 / 销项单头可带 `depcod_none`(Cowork 12-15 按批预选部门里选了「不记部门」):明确不记,不取单据簿 / 本机默认部门
DEPARTMENT_NONE_PAYLOAD_VERSION = 24
STOCK_NEGALLOW_PAYLOAD_VERSION = 25
SERVICE_CHOICE_PAYLOAD_VERSION = 26  # 25 是允许负库存（库存单），两个号并存
OPERATOR_DUE_DATE_PAYLOAD_VERSION = 27
# 28 不是载荷的新格式：库存行数量细过两位小数的写账件盖它（D-50，直写前按账套的数量位数设置核，``price_digits``），带换算的不盖。报到它 = 这一版自己写得对「主档没有的包装 + 换算率」的行（换成库存单位后单价跟着换，
# ``stock_units.sale_price``，缺陷 D-45）。服务端据此原样交票面的单位与换算；没报到的电脑，交单时先换成个数。
# 入库单人给的成本也一样（票面单位的成本折成每个的，``dbf_stock``，D-49）。必须与这两处修法在同一个包里。
PACK_LINES_PAYLOAD_VERSION = 28
# 29：仓间调拨 RL 可带部门码 ``depcod``（单头与两行明细同写，没带的照 RL 单据簿默认）。旧版整个丢掉、写成没有部门，所以带了它的调拨载荷盖 29，
# 旧版诚实拒收；不带的照旧。同一版起库存单（OU / JU / PI / TK）没带部门的照单据簿默认，``depcod_none`` 对库存单与调拨同样生效。
# 电脑只报一个最高号：报 29 就会被当成也写得对 28 的行，所以支持 29 的包必须含 28 那几处修法（D-45 / D-49 / D-50），不能单独发。
TRANSFER_DEPARTMENT_PAYLOAD_VERSION = 29
# 30：现购 / 现销不是付现金的，表头带账套的付款 / 收款方式 ``pay_method``（D-56，``pay_method.py``）。旧版不认、会记成付现金，所以盖 30，旧版诚实拒收；
# 付现金的、没带的照旧。报 30 就会被当成也写得对 28、29 的单，所以支持 30 的包必须含那两处（tests/test_pay_method.py 守着）。
PAY_METHOD_PAYLOAD_VERSION = 30
# 31：代录单的新对方带票面写明的账期天数（对方块 ``payterm``，12-24；与直写同一个键、同一份值）：代录开工前建档时写进新档 PAYTRM，已有的档不动。
# 旧版代录不收这个键、整单拒收，所以盖 31，旧版诚实拒收；直写带它照旧盖 21。报 31 就会被当成也写得对 27–30 的单，那几处必须在同一个包里。
OPERATOR_PARTY_TERMS_PAYLOAD_VERSION = 31
# 32：随单新建的物料，票面单位这本账的单位表里没有（行键 ``unit_new``，用户 12-30「连单位一起建」，``unit_code.create_missing``）：先在单位表里建一行，再按它
# 建物料、入数。采购、销售、库存单、代录开工前建档都一样。旧版不认这个键、整单停在「单位要人选」，所以盖 32，旧版诚实拒收。
NEW_UNIT_PAYLOAD_VERSION = 32
# 载荷 21 的新键名单（与服务端 ``express_rules.push.common.GUIDED_KEYS`` 逐个相同，tests/test_companion_contract.py 守着）
GUIDED_KEYS = {
    "header": ("guided", "due_date_be", "cash_account"),
    "line": ("unit_code", "acccod", "stkgrp", "cost_choice", "cost", "negallow"),
    "party": ("type", "payterm"),
}
# 代录（entry_mode = operator）可以带的载荷 21 行键：只有代录开工前建新物料用得上的这四个（单位码、科目组、分类、允许负库存，
# 11-12 晚主会话定）；带别的新键的代录单照旧拒收。服务端「代录单带这四键时盖 21 照派」由引导式那边对齐（接口约定第 8 节）。
OPERATOR_HEADER_KEYS = ("due_date_be",)  # 代录可以带的表头键（版本 ≥ 27）
OPERATOR_PARTY_KEYS = ("payterm",)  # 代录可以带的对方块的键（版本 ≥ 31）
OPERATOR_LINE_KEYS = ("unit_code", "acccod", "stkgrp", "negallow")
# 载荷 21 新增的原因码：三个 ``*_CHOICE`` 服务端转成引导卡上的一题，其余直接转人工
GUIDED_CHOICE_CODES = ("UNIT_CHOICE", "COST_BASIS_CHOICE", "CASH_ACCOUNT_CHOICE")
GUIDED_REFUSAL_CODES = ("UNIT_CODE_NOT_FOUND", "ITEM_GROUP_NOT_FOUND", "INVALID_DUE_DATE", "PARTY_TYPE_NOT_FOUND")
ENTRY_OPERATOR = "operator"
# 这一版 CC 桌面版能代录到哪些目标（心跳 ``operator_targets``，与宿主 ``express_operator.host.ASSEMBLERS`` 一致）。
# 服务端只把 Express 以外目标的代录单派给报了它的电脑；旧版不报 = 只有 Express。
OPERATOR_TARGETS = ("express",)
# MR.ERP 网页代录（第 2 步执行层，mrerp_operator）：第 0 步真站点探路通过前默认不报、不装；只有这个开关打开（开发 / 探路）
# 才报 ``mrerp``，站点才会把 MR.ERP 代录单派到这台。默认关 = 与第 1 步行为一致。
MRERP_OPERATOR_ENV = "PEARNLY_CC_MRERP_OPERATOR"


def mrerp_operator_enabled() -> bool:
    """开关打开、且不是云端那份 CC（云端不起 MR.ERP 成员、不代录 MR.ERP，runtime_mode）。"""
    import os

    from . import runtime_mode

    return os.environ.get(MRERP_OPERATOR_ENV, "").strip() == "1" and not runtime_mode.cloud()


def operator_targets() -> tuple:
    """心跳报的代录目标：默认只有 Express；开关打开才多报 MR.ERP。"""
    return OPERATOR_TARGETS + (("mrerp",) if mrerp_operator_enabled() else ())

ERR_PAYLOAD_VERSION = "ERR_PAYLOAD_VERSION"


def check_payload_version(payload: dict) -> Optional[str]:
    """payload_version 是否在本机支持集内。支持 → None;不支持 → 错误码字符串。"""
    got = (payload or {}).get("payload_version", 1)
    if got in SUPPORTED_PAYLOAD_VERSIONS:
        return None
    return ERR_PAYLOAD_VERSION
