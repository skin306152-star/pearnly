"""MR.ERP 发票导入：登录 → 选账套 → 核对菜单 → 导入 5 步 → 逐行回读 report → 在所选菜单列表里回读才算成功。

来源：旧线上 ec2e5c957e6b · `services/erp/mrerp_http/adapter.py`（`MrErpHttpAdapter`）。
导入 5 步：formupload（先 GET 建服务器侧导入上下文）→ component/uploadexcel → formrdpc（预览）→
component/importpc（确认）→ component/report（importpc 回纯数字时逐行判；回 "1" 全部成功；
非数字体 = 服务器异常，整批诚实置失败）。同一 MR.ERP 账号串行（旧 `mrerp_session_lock`）。

与旧版的差异：
  · 会话用 `mrerp.session`（与只读目录采集共用；公网地址校验、不许跳出原站点）；
  · 会话、同账号锁、被踢标记与会话复用都从 `mrerp.account.use` 拿（11-11 起所有登录点同一入口；拿不到锁就报错，不放行）；
  · `import_sent`：importpc 一旦发出就置真——之后任何异常都是**结果不明**（可能已落库），
    调用方不得当失败重推（旧 `confirmed_push_reservation.mark_reserved_push_unknown` 同一判据）；
  · 「今天」由调用方注入（分流判定用）；失败只留原因码，不带四语展示文案。

有意变化（2026-09-28，MR.ERP 推送假成功，旧线上同样有此缺陷）：
  · selmenu 不写死：每次推送读这次打开的导入页选项，只用已关联日记账的；这份账套选过的以选过的为准
    （`mappings['_mrerp_menus']`，准备推送时冻结），失效就这张票停下请人重选，不自动换
    （规则见 `mrerp/menus.py`）。上传前紧挨着那次必需的 formupload GET 再核一次；
  · importpc 回 "1" 或 report 行空备注都**不**直接算成功：先 GET `{列表模块}/allview.php?idmenu=所选菜单`
    （写会话、看是否提示未关联日记账），再 POST `component/showdata.php` 按我方单号查，列表里以我方单号结尾的
    那一行才算成功，记下 MR.ERP 实际单号（菜单前缀 + 我方单号）；查不到 = 结果不明（`unknown`，要人工核对）；
  · 「单号已存在」同样要在所选菜单里查到才算已推过（MR.ERP 查重只在同一菜单 + 带前缀单号内）。
"""
from __future__ import annotations

import logging
import re
import time
from contextlib import ExitStack
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from pearnly_core.express_rules.contracts.push import explicit_direction
from pearnly_core.mrerp.push.duplicates import is_already_pushed_error
from pearnly_core.mrerp import account as mrerp_account
from pearnly_core.mrerp import kick_mark as account_kick
from pearnly_core.mrerp.session import MrErpSession, SessionError
from pearnly_core.mrerp.master_reader import MasterReader
from pearnly_core.mrerp.push import readback, routing
from pearnly_core.mrerp.push.defaults import CASH_SUPPLIER_NOT_CREATED, AccountDefaults, Missing, tag_default_changed
from pearnly_core.mrerp.push.account_valve import ACCOUNT_REVIEW_CODE, account_gate, tag_account_review
from pearnly_core.mrerp.push.models import (
    FailedRow,
    ImportResult,
    MRERPAccountInUseError,
    MRERPAuthError,
    MRERPBusinessError,
    MRERPTechnicalError,
    SuccessRow,
)
from pearnly_core.mrerp.push.modules import MrErpModule, get_module
from pearnly_core.mrerp.push.preview_parse import TAGSTRIP_RE, parse_preview_form, preview_hints
from pearnly_core.mrerp.push.report_parse import parse_master_report
from pearnly_core.mrerp.push.report_parser import parse_import_report
from pearnly_core.mrerp.push.xlsx import generator as _gen
from pearnly_core.mrerp.push.xlsx.fmt import history_number
from pearnly_core.mrerp.push.xlsx.fmt import printed_invoice_no
from pearnly_core.mrerp import masters as master_rules
from pearnly_core.mrerp.masters import UNREADABLE as MASTER_UNREADABLE
from pearnly_core.mrerp import menus as mrerp_menus

logger = logging.getLogger(__name__)


# 主档导入报「这个码已存在」（imparmas / impapmas / impstkmas importpc.php 的 รหัสลูกค้า / รหัสผู้จำหน่าย /
# รหัสสินค้า[เพื่อซื้อ|เพื่อขาย]ดังกล่าวมีอยู่ในระบบแล้ว）
_CODE_EXISTS = re.compile(r"รหัส(?:ลูกค้า|ผู้จำหน่าย|สินค้า(?:เพื่อซื้อ|เพื่อขาย)?)ดังกล่าวมีอยู่ในระบบแล้ว")

# 等同账号的锁最多多久；等不到不算失败，回去排着下一轮再来（`push.again.WAIT`）。要短于 Cowork 的领取时限
# （`ack_rules.LEASE_SECONDS` 120 秒）：原来等 180 秒，等着等着被巡检当成进程没了、先判成结果不明（12-26 实测）
LOCK_WAIT_SECONDS = 60.0

# 票上缺东西停下的几种（金额对不上、客户没对上 MR.ERP 等不是缺）
LACKING_CODES = ("ERR_NO_CLIENT", "ERR_NO_INVOICE_NO", "ERR_NO_INVOICE_DATE", "ERR_NO_TOTAL_AMOUNT", "ERR_NO_SUBTOTAL_VAT")

READBACK_NOT_FOUND = "ERR_MRERP_READBACK_NOT_FOUND"
READBACK_NOT_LINKED = "ERR_MRERP_READBACK_NOT_LINKED"


class MrErpImport:
    def __init__(self, *, system_url: str, username: str, password: str, comidyear: str, seldb: str,
                 doc_type: str = "sales_credit", lock_timeout: float = LOCK_WAIT_SECONDS):
        if not system_url or not username or not password:
            raise MRERPAuthError("system url, username and password are required")
        self.login_url = system_url.rstrip("/")
        self._username, self._password = username, password
        self.comidyear, self.seldb = str(comidyear), str(seldb)
        self.module: MrErpModule = get_module(doc_type)
        self._lock_timeout = lock_timeout
        self._sess: Optional[MrErpSession] = None
        self._stack: Optional[ExitStack] = None
        self._last_preview_html = ""
        self.import_sent = False
        self.on_sent = None  # 确认导入发出前叫一次（带 ``sent``）
        self.sent: Dict[str, Any] = {}  # 发出的这一张去哪里找（`recheck.sent_of`）：结果不明时系统自己按它回查
        # 这次会话读到的导入页选项（导入页 → 选项 | None），调用方存下来给选择入口用。
        self.observed_menus: Dict[str, Optional[List[Dict[str, Any]]]] = {}
        # 这家公司的导入值（推送时按主档算，见 mrerp/push/defaults.py）；自建主档要的值定不下来时记下原因码。
        self.account_defaults: Optional[AccountDefaults] = None
        self._parties = None  # 对方名录（`known_parties.Directory`），整次推送共用
        self.default_reason: Optional[str] = None
        self._fresh_items: Dict[str, str] = {}  # 这次会话随单新建的物料 → 建档用的单位

    # ---- lifecycle ---------------------------------------------------

    def __enter__(self) -> "MrErpImport":
        # 会话从共用入口拿（`mrerp.account.use`，11-11）：同账号锁、被踢标记、接上缓存会话、被踢记标记都在那里。推送任务一律不算
        # 「人点的」：人点的推送入口在排任务之前已清过标记（11-09 风险 7），这里有标记就不发任何请求，直接失败成
        # ``ERR_MRERP_ACCOUNT_IN_USE``（记录进「待处理」）。
        stack = ExitStack()
        try:
            self._sess = stack.enter_context(mrerp_account.use(self.login_url, self._username, self._password,
                                                               manual=False, lock_wait=self._lock_timeout))
        except mrerp_account.Marked:
            stack.close()
            raise MRERPAccountInUseError(f"{account_kick.CODE}: signed in elsewhere, waiting for a manual push") from None
        except SessionError as error:
            stack.close()
            raise self._mapped(error) from None
        except BaseException:
            stack.close()
            raise
        self._stack = stack
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        stack, self._stack, self._sess = self._stack, None, None
        if stack is not None:
            stack.__exit__(exc_type, exc, tb)

    @staticmethod
    def _mapped(error: SessionError):
        if error.code == "ERR_ACCOUNT_IN_USE":
            return MRERPAccountInUseError(str(error))
        mapped = MRERPAuthError(str(error)) if error.code == "ERR_AUTH" else MRERPTechnicalError(str(error))
        mapped.temporary = error.temporary
        return mapped

    def _prepare(self, module) -> None:
        """登录 + 选账套（幂等）；idus 从这次要导入的模块页抓（旧版 prepare(formupload) 同法）。"""
        try:
            self._sess.prepare(self.comidyear, self.seldb, f"{module.path}/formupload.php?idmenu={module.idmenu}")
        except SessionError as error:
            raise self._mapped(error) from None

    def _request(self, method: str, path: str, **kwargs):
        try:
            return self._sess.request(method, path, **kwargs)
        except SessionError as error:
            raise self._mapped(error) from None

    def fill_party_tax(self, who, code: str, name: str, tax: str, until: Optional[float] = None) -> str:
        """补这份对方档的税号（`party_tax.fill`）；在写成、回读完之后调，会换掉会话里的当前菜单。"""
        from pearnly_core.mrerp.push import party_tax

        main = self._request("GET", "login/mainmenu.php", params={"comidyear": self.comidyear, "seldb": self.seldb},
                             headers={"Referer": f"{self.login_url}/login/selectdb.php"}).text or ""
        return party_tax.fill(self._request, self.login_url, main, who, code, name, tax, until)

    def note_sent(self, selmenu, number, total=None, **more) -> None:
        """确认导入发出之前调：记下去哪里找这一张，交给产品先存好（发出后进程被杀也找得到）。"""
        from pearnly_core.mrerp.push import recheck

        self.sent = recheck.sent_of(self.module.listing_module, selmenu, number, total, doc_type=self.module.doc_type,
                                    mrerp_menu=getattr(self, "_menu_label", ""), **more)
        if self.on_sent is not None:
            self.on_sent(self.sent)

    # ---- 主入口 -------------------------------------------------------

    def upload_routed_batch(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any], *,
                            today: date) -> ImportResult:
        """按每张票的方向 / 付款 / 货费分流到对应导入模块后推送（见 routing.route_and_upload）。

        有票没有明确方向时，先读这家公司在 MR.ERP 登记的税号放进 ``mappings['_account_tax_id']``：工作空间税号判不出
        方向时按它判，方向闸也认它（事务所替客户记账，2026-10-19，同 Express 按账套税号判）。读不到 / 不是有效税号就不放，
        照旧只按工作空间税号。都有明确方向时不读（方向与方向闸都用不到）。"""
        if self._sess is None:
            raise RuntimeError("MrErpImport used outside `with` block")
        self.note_account_tax(histories, mappings)
        return routing.route_and_upload(self, histories, mappings, today=today)

    def note_account_tax(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any]) -> None:
        """有票没有明确方向时读这家公司在 MR.ERP 登记的税号放进 ``mappings['_account_tax_id']``（直写与代录准备同一步）。"""
        if isinstance(mappings, dict) and any(not explicit_direction(h, h) for h in histories):
            tax = routing.account_tax(self._reader(mappings).company_tax())
            if tax:
                mappings["_account_tax_id"] = tax

    def _reader(self, mappings: Dict[str, Any]) -> MasterReader:
        """登录选好账套后的主档读取（同一次会话共用一次，`upload_invoice_batch` 接着用）。"""
        self._prepare(self.module)
        if self.account_defaults is None:
            self.account_defaults = AccountDefaults(MasterReader(self._request, self.login_url),
                                                    (mappings or {}).get("_mrerp_defaults"))
        return self.account_defaults.reader

    def upload_invoice_batch(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any], *,
                             today: date) -> ImportResult:
        if not histories:
            return ImportResult(total=0)
        if self._sess is None:
            raise RuntimeError("MrErpImport used outside `with` block")
        t0 = time.time()
        original = histories
        valid, failed, selmenu = self.ready_rows(histories, mappings)
        if not valid:
            return self._result(original, [], failed, t0, 0)
        m = self.module
        unsettled_failed, preflight_failed = failed, []
        xlsx_bytes = _gen.generate_xlsx(valid, mappings, sheet_kind=m.sheet_kind, expense=m.expense)
        expected = [_gen.derive_mrerp_invoice_no(h) for h in valid]

        # 主档自建换掉了会话里的导入上下文：上传前必需的那次 formupload GET 顺便再核一次菜单（期间被改就停）。
        _, reason = mrerp_menus.resolve(self._read_menus(m), selmenu)
        if reason:
            return self._result(original, [], unsettled_failed + preflight_failed
                                + [self._fail_row(h, [reason]) for h in valid], t0, 0)
        self._upload_xlsx(xlsx_bytes, selmenu=selmenu, opened=True)
        form_fields, row_ids, idus_form = self._fetch_preview(selmenu=selmenu)
        if not row_ids:
            hints = preview_hints(self._last_preview_html or "")
            msg = "preview has no importable rows (xlsx rejected server-side)"
            if hints:
                msg += ": " + " / ".join(hints[:3])
            raise MRERPBusinessError(msg)
        if len(expected) == 1:  # 产品一次只推一张
            self.note_sent(selmenu, expected[0], history_number(valid[0], "total_amount"))
        self.import_sent = True
        raw = self._confirm_import(form_fields, row_ids)

        success_rows, failed_rows, unknown_rows = self._classify(valid, expected, raw, idus_form, selmenu)
        res = self._result(original, success_rows, unsettled_failed + preflight_failed + failed_rows,
                           t0, len(xlsx_bytes))
        res.unknown = unknown_rows
        return res

    def ready_rows(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any]
                   ) -> Tuple[List[Dict[str, Any]], List[FailedRow], Optional[str]]:
        """这一组（当前模块）到「可以写进 MR.ERP」为止的准备：方向闸、导入值（分店 / 部门…）、科目安全阀、菜单、自建对方、
        preflight、自建商品 → (能写的票, 挡下的行, 所选菜单号)。直写（生成导入表、上传）与代录准备（出网页表单要填的值，
        `push.operator_draft`）都从这里接着走，同一套判断、同一次建档。定不下来时能写的票为空、菜单号为 None。"""
        if self._sess is None:
            raise RuntimeError("MrErpImport used outside `with` block")
        m = self.module
        if not m.verified or m.doc_type not in mrerp_menus.PAGE_OF:
            raise MRERPBusinessError(f"doc_type={m.doc_type} direct-write not ready")

        # 方向闸:进项还是销项判不出的单停下问一次(routing.direction_unsettled);方向明确的别家票照常写。
        histories, unsettled_failed = self._hold_unsettled(histories, mappings)
        if not histories:
            return [], unsettled_failed, None

        # 这家公司的导入值（分店 / 部门 / 员工 / 收款科目等）：按这次读到的主档、这份账套选过的值与规则算，定不下来就
        # 不推、不建主档（规则见 mrerp/masters.py）。参考科目、称谓、总店只有网页，会改写会话里的当前菜单，
        # 所以在打开导入页之前读。
        self._prepare(m)
        self.default_reason = None
        self._reader(mappings)  # 同一次会话里几组单据（赊销 / 现金）共用一次读取
        try:
            self.account_defaults.reader.reference()
            self.account_defaults.reader.prefixes()
            self.account_defaults.reader.head_branch()
            self.account_defaults.header(mappings, histories, sales=m.doc_type.startswith("sales"),
                                         cash_sale=m.doc_type == "sales_cash")
        except Missing as missing:
            return [], unsettled_failed + [self._fail_row(h, [missing.reason]) for h in histories], None

        # 科目安全阀(主动层):这家公司的科目表(上面读到的)里没有要用的科目码 → 全挡下退回用户配置(不硬建)。
        review = account_gate(mappings)
        if review:
            reasons = [ACCOUNT_REVIEW_CODE, ", ".join(review)]
            return [], unsettled_failed + [self._fail_row(h, reasons) for h in histories], None

        # 菜单：这次打开的导入页里，这份账套选过的（或唯一一个）已关联日记账的菜单；定不下来就不推、不建主档。
        chosen = ((mappings or {}).get("_mrerp_menus") or {}).get(m.doc_type)
        menu, reason = mrerp_menus.resolve(self._read_menus(m), chosen)
        if reason:
            return [], unsettled_failed + [self._fail_row(h, [reason]) for h in histories], None
        selmenu = menu["idmenu"]
        self._menu_label = str(menu.get("label") or "")

        # 税务发票号（第 11 列）：票面没有的同 MR.ERP 网页默认 = 菜单前缀 + 单号，前缀读这个菜单的新单表单（`fmt.mrerp_bill_no`）。
        # 当前这一组用；会改写会话里的当前菜单，后面自建主档与上传前都会重开导入页。
        mappings.pop("_mrerp_menu_prefix", None)
        if any(not printed_invoice_no(h) for h in histories):
            prefix = self.account_defaults.reader.menu_prefix(m.listing_module, selmenu)
            if prefix is None:
                return [], unsettled_failed + [self._fail_row(h, [MASTER_UNREADABLE]) for h in histories], None
            mappings["_mrerp_menu_prefix"] = prefix

        # 现购（采购已付）：第 9 列记账用的现金供应商，定不下来的现购票停下（同一批的赊购照写）。
        if m.sheet_kind == "purchase":
            histories, cash_failed = self._cash_supplier(histories, mappings)
            unsettled_failed = unsettled_failed + cash_failed
            if not histories:
                return [], unsettled_failed, None

        # 先认 MR.ERP 里已有的对方档：认到的挂它，要人选的停下，读不到名录也停下，都不新建（D-104）
        if m.doc_type.startswith("sales") or m.sheet_kind == "purchase":
            histories, party_failed = self._known_parties(histories, mappings, sales=m.doc_type.startswith("sales"))
            unsettled_failed = unsettled_failed + party_failed
            if not histories:
                return [], unsettled_failed, None

        # 缺对手方主数据则自建并注入码(须在 preflight 前)· 销项建买方客户 / 采购建卖方供应商。
        if m.doc_type.startswith("sales"):
            from pearnly_core.mrerp.push.autocreate import provision_customers

            provision_customers(self, histories, mappings)
        elif m.sheet_kind == "purchase":  # purchase + purchase_expense 共用 impaptran 供应商自建
            from pearnly_core.mrerp.push.autocreate import provision_suppliers

            provision_suppliers(self, histories, mappings)

        if self.default_reason:  # 自建主档要的值定不下来（要人选 / 选过的没了）：这批不推
            return [], unsettled_failed + [self._fail_row(h, [self.default_reason]) for h in histories], None

        valid, preflight_failed = self._preflight(histories, mappings)
        if not valid:
            return [], unsettled_failed + preflight_failed, None

        # 销/采:明细行对不上已有商品则自建并注入码(在生成 xlsx 前)
        if m.doc_type.startswith("sales") or m.sheet_kind == "purchase":
            from pearnly_core.mrerp.push.autocreate import provision_products

            provision_products(self, valid, mappings)
            if self.default_reason:
                return [], unsettled_failed + preflight_failed + [self._fail_row(h, [self.default_reason])
                                                                 for h in valid], None
            if not m.expense:  # 数量换成 MR.ERP 那件物料记账的单位（D-80）；费用只用一件通用费用物料，不换
                valid, unit_failed = self._line_units(valid, mappings, sales=m.doc_type.startswith("sales"))
                preflight_failed = preflight_failed + unit_failed
                if not valid:
                    return [], unsettled_failed + preflight_failed, None

        return valid, unsettled_failed + preflight_failed, selmenu

    def _line_units(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any], *, sales: bool
                    ) -> Tuple[List[Dict[str, Any]], List[FailedRow]]:
        """各票的数量换成 MR.ERP 记账的单位（`defaults.line_units`）→ (能写的, 挡下的)：只挡单位定不了的那几张。"""
        kept, failed = [], []
        for history in histories:
            reason = self.account_defaults.line_units(history, mappings, sales=sales, fresh=self._fresh_items)
            if reason:
                failed.append(self._fail_row(history, [reason]))
            else:
                kept.append(history)
        return kept, failed

    def _known_parties(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any], *, sales: bool
                       ) -> Tuple[List[Dict[str, Any]], List[FailedRow]]:
        """各票的对方在 MR.ERP 里是哪个档（`known_parties.settle`，认到的记在票上）→ (接着走的, 停下的)。没有对方身份的（散客现金客户、
        现金供应商）与配过固定对应的不判，照旧。候选行记进主档观测，回来出题用。"""
        from pearnly_core.mrerp.push import autocreate, known_parties

        direction, kept, failed = "sales" if sales else "purchase", [], []
        for history in histories:
            derived = autocreate.derived_party_code(history, mappings, sales=sales)
            if not derived:
                kept.append(history)
                continue
            if self._parties is None:  # 整次推送共用一份：分几组导入时，读不到的不会每组再等一遍
                account_set = f"{self.comidyear}:{self.seldb}"
                self._parties = known_parties.Directory(
                    self.account_defaults.reader, self._request,
                    lambda side: known_parties.cache_name(self.login_url, self._username, self._password, account_set, side),
                    lambda side: known_parties.export_lock(self.login_url, account_set, side))
            reason, rows = known_parties.settle(history, mappings, direction, self._parties, derived)
            if rows:  # 这张票那一组现读到的样子，停不停都存回去（盖掉旧的候选）
                found = self.account_defaults.observed.setdefault(master_rules.PARTIES, {}).setdefault(known_parties.SIDES[direction], [])
                found.extend(row for row in rows if row not in found)
            if not reason:
                kept.append(history)
                continue
            failed.append(self._fail_row(history, [reason]))
        return kept, failed

    def _cash_supplier(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any]
                       ) -> Tuple[List[Dict[str, Any]], List[FailedRow]]:
        """这组里有现购票 → 定记账用的现金供应商放进 ``mappings['_mrerp_cash_supplier']``（`defaults.cash_supplier`，要自建就
        在这里建）；定不下来 → 现购票停下、给原因码。没有现购票什么都不做。"""
        from pearnly_core.mrerp.push.xlsx.purchase import is_cash_purchase

        cash = [h for h in histories if is_cash_purchase(h)]
        if not cash or mappings.get("_mrerp_cash_supplier"):
            return histories, []
        try:
            code, account = self.account_defaults.cash_supplier()
        except Missing as missing:
            reason = missing.reason
        else:
            if account is None or self.create_suppliers(
                    [{"code": code, "name": code, "tax_id": "", "account": account}], mappings).get(code):
                mappings["_mrerp_cash_supplier"] = code
                return histories, []
            reason = self.default_reason or CASH_SUPPLIER_NOT_CREATED
            self.default_reason = None  # 只挡现购票；同批赊购的自建另算
        return ([h for h in histories if not is_cash_purchase(h)], [self._fail_row(h, [reason]) for h in cash])

    def _fail_row(self, h: Dict[str, Any], reasons: List[str]) -> FailedRow:
        return FailedRow(invoice_no=_gen.derive_mrerp_invoice_no(h), reasons=reasons, original=h)

    def _hold_unsettled(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any]
                        ) -> Tuple[List[Dict[str, Any]], List[FailedRow]]:
        """方向闸(`routing.direction_unsettled`):_own_tax_id(工作空间税号)或 _account_tax_id(这家公司在 MR.ERP
        登记的税号)有一个才启用(否则全放行)。"""
        own = mappings.get("_own_tax_id") if isinstance(mappings, dict) else None
        account = mappings.get("_account_tax_id") if isinstance(mappings, dict) else None
        if not own and not account:
            return histories, []
        expected = "sales" if self.module.doc_type.startswith("sales") else "purchase"
        kept: List[Dict[str, Any]] = []
        failed: List[FailedRow] = []
        for h in histories:
            if routing.direction_unsettled(h, h, own_tax_id=own, expected_direction=expected, account_tax_id=account):
                failed.append(self._fail_row(h, [routing.DIRECTION_UNKNOWN_CODE]))
            else:
                kept.append(h)
        return kept, failed

    # ---- 自建主数据 --------------------------------------------------

    def create_customers(self, customers: List[Dict[str, Any]], mappings: Dict[str, Any]) -> Dict[str, bool]:
        """自建客户(idempotent)· 导入 imparmas · 返回 {客户码: 成功}。已存在视为成功。
        类型 / 应收科目 / 销售员等取这家公司的主档（mrerp/push/defaults.py），定不下来就不建、记下原因码。"""
        try:
            records, shared = self._defaults().customers(customers)
        except Missing as missing:
            return self._not_created(customers, missing)
        return self._import_masters(get_module("master_customer"), records, {**mappings, **shared}, "A")

    def create_products(self, products: List[Dict[str, Any]], mappings: Dict[str, Any], expense: Optional[bool] = None) -> Dict[str, bool]:
        """自建商品(idempotent)· 导入 impstkmas · 返回 {商品码: 成功，或 MR.ERP 里已有那件的代码}。
        分类 / 科目取这家公司的主档与参考科目，单位逐件带（`AccountDefaults.new_items`）；费用物料取这份账套选的费用科目与单位。
        ``expense``：建的是不是通用费用物料（没给按这一组是不是费用采购；货品采购里有记费用的行时建那一件，`autocreate`）。"""
        expense = bool(getattr(self.module, "expense", False)) if expense is None else bool(expense)
        defaults, there = self._defaults(), {}
        try:
            values = defaults.products(expense=expense)
            if not expense:
                products, there = defaults.new_items(products)
        except Missing as missing:
            return self._not_created(products, missing)
        results = self._import_masters(get_module("master_product"), products, {**mappings, **values}, "C")
        if not expense:
            made = [row for row in products if results.get(row["code"])]
            defaults.created([row["name"] for row in made])
            self._fresh_items.update({row["code"]: row["unit"] for row in made})
        return {**results, **there}

    def create_suppliers(self, suppliers: List[Dict[str, Any]], mappings: Dict[str, Any]) -> Dict[str, bool]:
        """自建供应商(idempotent)· 导入 impapmas · 返回 {供应商码: 成功}。已存在视为成功。"""
        try:
            records, shared = self._defaults().suppliers(suppliers)
        except Missing as missing:
            return self._not_created(suppliers, missing)
        return self._import_masters(get_module("master_supplier"), records, {**mappings, **shared}, "A")

    def _defaults(self) -> AccountDefaults:
        if self.account_defaults is None:  # 只建主档、没走 upload_invoice_batch 的调用（测试 / 工具）
            self._prepare(self.module)
            self.account_defaults = AccountDefaults(MasterReader(self._request, self.login_url), {})
        return self.account_defaults

    def _not_created(self, records: List[Dict[str, Any]], missing: "Missing") -> Dict[str, bool]:
        self.default_reason = self.default_reason or missing.reason
        return {str(r.get("code") or ""): False for r in records if r.get("code")}

    def _import_masters(self, module, records: List[Dict[str, Any]], mappings: Dict[str, Any],
                        code_col: str) -> Dict[str, bool]:
        """自建主数据通用流:导入 → raw=1 全成功;否则读 report 判逐行(空备注/已存在=成功)。"""
        codes = [str(r.get("code") or "") for r in records if r.get("code")]
        if not codes:
            return {}
        if self._sess is None:
            raise RuntimeError("MrErpImport used outside `with` block")
        xlsx = _gen.generate_xlsx(records, mappings, sheet_kind=module.sheet_kind)
        self._prepare(module)
        self._upload_xlsx(xlsx, module=module)
        form_fields, row_ids, idus_form = self._fetch_preview(module=module)
        if not row_ids:
            return {c: False for c in codes}
        raw = self._confirm_import(form_fields, row_ids, module=module)
        if raw == "1":
            return {c: True for c in codes}
        notes = parse_master_report(self._fetch_report(idus_form, module=module), code_col=code_col)
        # 空备注 = 新建成功；「รหัส…ดังกล่าวมีอยู่ในระบบแล้ว」（这个**码**已存在）= 幂等重复，视为成功。
        # 只有「ชื่อสินค้า…มีอยู่ในระบบแล้ว」（同名的另一个码已存在）不算：码并没有建出来（2026-10-08 按 MR.ERP 源码修，
        # 旧线上只看「มีอยู่ในระบบแล้ว」，把同名不同码当成已建好，后面的单据才因码不存在失败）。
        return {c: (not notes.get(c) or bool(_CODE_EXISTS.search(notes.get(c, "")))) for c in codes}

    # ---- 5 步 --------------------------------------------------------

    def _open_form(self, module=None) -> str:
        """GET 目标模块的 formupload（导入页），返回页面。"""
        m = module or self.module
        r = self._request("GET", f"{m.path}/formupload.php?idmenu={m.idmenu}",
                          headers={"Referer": f"{self.login_url}/login/mainmenu.php"})
        return r.text or ""

    def _read_menus(self, module) -> Optional[List[Dict[str, Any]]]:
        """打开导入页并读出菜单选项；页上没有菜单下拉返回 None。读到的记进 observed_menus（读不到的不记，
        免得一次掉线把选择入口里已知的选项冲掉）。"""
        options = mrerp_menus.parse_options(self._open_form(module))
        if options is not None:
            self.observed_menus[module.path] = options
        return options

    def _upload_xlsx(self, xlsx_bytes: bytes, module=None, *, selmenu: str = "", opened: bool = False) -> None:
        m = module or self.module
        # ★必须先显式 GET 目标模块的 formupload:老 PHP 按「最后打开的 form」在服务器 session 存导入上下文;
        # 主档自建先跑会吃掉首次导航 → 后续导入带错上下文 → importpc 空消息假成功(2026-07-09 真机根因)。
        # opened=True:调用方刚为核对菜单 GET 过,中间没有别的导入请求。
        if not opened:
            self._open_form(m)
        r = self._request(
            "POST", f"{m.path}/component/uploadexcel.php",
            files={"uploadfile": ("import.xlsx", xlsx_bytes,
                                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"idus": str(self._sess.idus), "selmenu": selmenu},
            headers={"Referer": f"{self.login_url}/{m.path}/formupload.php?idmenu={m.idmenu}",
                     "X-Requested-With": "XMLHttpRequest", "Origin": self.login_url},
        )
        body = (r.text or "").strip()
        if r.status_code >= 400:
            raise MRERPBusinessError(f"upload rejected {r.status_code}: {body[:200]}")
        # 成功 = 空 body;非空 = 错误描述(JS 会 alert)
        if body:
            raise MRERPBusinessError(f"upload rejected: {body[:300]}")

    def _fetch_preview(self, module=None, *, selmenu: str = "") -> Tuple[List[Tuple[str, str]], List[str], Optional[str]]:
        # 主数据导入(imparmas/impstkmas…)没有菜单:selmenu 发空串。
        m = module or self.module
        r = self._request(
            "POST", f"{m.path}/formrdpc.php",
            data={"idus": str(self._sess.idus), "selmenu": selmenu},
            headers={"Referer": f"{self.login_url}/{m.path}/formupload.php?idmenu={m.idmenu}",
                     "Content-Type": "application/x-www-form-urlencoded", "Origin": self.login_url},
        )
        self._last_preview_html = r.text or ""
        if r.status_code >= 400:
            raise MRERPBusinessError(f"preview failed {r.status_code}")
        return parse_preview_form(self._last_preview_html)

    def _confirm_import(self, form_fields: List[Tuple[str, str]], row_ids: List[str], module=None) -> str:
        """按浏览器 FormData(#frmimport1) 提交整表(全 hidden + 勾选 cbimport)。"""
        m = module or self.module
        files: List[Tuple[str, Tuple[Optional[str], str]]] = [(name, (None, value)) for name, value in form_fields]
        have = {n for n, _ in form_fields}
        if "cballfrmimport1" not in have:
            files.append(("cballfrmimport1", (None, "on")))
        for rid in row_ids:
            key = f"cbimport[{rid}]"
            if key not in have:
                files.append((key, (None, str(rid))))
        r = self._request(
            "POST", f"{m.path}/component/importpc.php", files=files,
            headers={"Referer": f"{self.login_url}/{m.path}/formrdpc.php",
                     "X-Requested-With": "XMLHttpRequest", "Origin": self.login_url},
        )
        raw = (r.text or "").strip()
        if r.status_code >= 400:
            raise MRERPBusinessError(f"importpc rejected {r.status_code}: {raw[:200]}")
        if not raw:
            raise MRERPBusinessError("importpc returned empty body (unknown state)")
        return raw

    def _fetch_report(self, idus_form: Optional[str], module=None) -> bytes:
        m = module or self.module
        r = self._request("POST", f"{m.path}/component/report.php",
                          data={"numform": "1", "idus": str(idus_form or self._sess.idus)},
                          headers={"Referer": f"{self.login_url}/{m.path}/formrdpc.php"})
        if r.status_code >= 400 or not r.content:
            raise MRERPBusinessError(f"report.php failed {r.status_code} ({len(r.content)}B)")
        return r.content

    # ---- 分类:report 判受理 → 所选菜单列表回读判落库 ------------------------

    def _classify(self, valid: List[Dict[str, Any]], expected: List[str], raw: str, idus_form: Optional[str],
                  selmenu: str) -> Tuple[List[SuccessRow], List[FailedRow], List[FailedRow]]:
        """→ (成功, 失败, 结果不明)。成功只来自回读查到；受理了却查不到的是结果不明（可能已落库）。"""
        by_inv = {inv: h for inv, h in zip(expected, valid)}

        def _fail(inv: str, reasons: List[str]) -> FailedRow:
            return FailedRow(invoice_no=inv, reasons=reasons, original=by_inv.get(inv, {}))

        if raw == "1":
            # importpc "1" = 全部受理 · 不出报告;落没落进所选菜单要回读
            accepted, failed, already = list(expected), [], set()
        elif not raw.strip().isdigit():
            # 非数字体(alert/script/Error…)= 服务器异常:此时 report 备注列全空,逐行判会把整批误判成功
            # 且实际不落库(2026-07-09 真机 453 假绿三连)→ 全部诚实置失败。
            summary = TAGSTRIP_RE.sub("", raw).strip()[:120]
            reasons = ["ERR_MRERP_IMPORT_ERROR"] + ([summary] if summary else [])
            return [], [_fail(inv, reasons) for inv in expected], []
        else:
            # 纯数字(如 "2")= 正常受理但有逐行结果 → 必拉 report 逐行判定,不臆断
            report = parse_import_report(self._fetch_report(idus_form))
            accepted = list(report.success)
            already = {row.invoice_no for row in report.failed if is_already_pushed_error("; ".join(row.reasons))}
            accepted += [inv for inv in expected if inv in already and inv not in accepted]
            # 科目安全阀:report 报科目未匹配 → 归为 ERR_ACCOUNT_NEEDS_REVIEW(退回用户配置,不硬建)
            failed = [_fail(row.invoice_no, tag_default_changed(tag_account_review(list(row.reasons))))
                      for row in report.failed if row.invoice_no not in already]
            seen = set(accepted) | {f.invoice_no for f in failed}
            failed.extend(_fail(inv, ["report did not mention this invoice"]) for inv in expected if inv not in seen)

        found, problem = self._read_back(selmenu, accepted)
        success: List[SuccessRow] = []
        unknown: List[FailedRow] = []
        for inv in accepted:
            row = found.get(inv)
            if row is None:
                unknown.append(_fail(inv, [READBACK_NOT_LINKED if problem == "not_linked" else READBACK_NOT_FOUND]))
            else:
                success.append(SuccessRow(invoice_no=inv, mrerp_bill_no=row.docno, original=by_inv.get(inv, {}),
                                          already_pushed=inv in already, doc_type=self.module.doc_type,
                                          menu=getattr(self, "_menu_label", ""), listed_amount=row.amount))
        return success, failed, unknown

    def _read_back(self, selmenu: str, invoice_nos: List[str]) -> Tuple[Dict[str, readback.ListedRow], Optional[str]]:
        """在所选菜单的列表里逐张按单号查 → ({我方单号: 列表行}, 列表页问题)。列表页提示未关联日记账就不查。"""
        if not invoice_nos:
            return {}, None
        listing = self.module.listing_module
        page = self._request("GET", f"{listing}/allview.php?idmenu={selmenu}",
                             headers={"Referer": f"{self.login_url}/login/mainmenu.php"})
        problem = readback.listing_problem(page.text or "")
        if problem:
            logger.warning("[mrerp-readback] menu=%s listing unusable: %s", selmenu, problem)
            return {}, problem
        found: Dict[str, readback.ListedRow] = {}
        for inv in invoice_nos:
            r = self._request(
                "POST", f"{listing}/component/showdata.php",
                data={"showdata_numrows": str(readback.PAGE_ROWS), "showdata_pages": "1", "searchdataval": inv},
                headers={"Referer": f"{self.login_url}/{listing}/allview.php", "X-Requested-With": "XMLHttpRequest",
                         "Origin": self.login_url})
            row = readback.find(readback.parse_rows(r.text or ""), inv) if r.status_code < 400 else None
            if row is not None:
                found[inv] = row
        logger.info("[mrerp-readback] menu=%s found=%d/%d", selmenu, len(found), len(invoice_nos))
        return found, None

    # ---- helpers -----------------------------------------------------

    def _lacking(self, history: Dict[str, Any], mappings: Dict[str, Any]) -> List[str]:
        """这张票上缺哪几样，判据同各模块的预检（采购没有供应商时记现金供应商，不算缺；有客户、只是没对上 MR.ERP 的不是票上缺）。"""
        from pearnly_core.express_rules.push import missing
        from pearnly_core.mrerp.push.xlsx.lookups import resolve_customer_code

        found = [] if history.get("invoice_date") else [missing.DATE]
        if self.module.sheet_kind == "purchase" or self.module.expense:
            return found
        if not history.get("client_id") and not resolve_customer_code(history, mappings):
            found.append(missing.CUSTOMER)
        if not (history.get("invoice_no") or history.get("invoice_number")):
            found.append(missing.NUMBER)
        return found

    def _preflight(self, histories: List[Dict[str, Any]], mappings: Dict[str, Any]
                   ) -> Tuple[List[Dict[str, Any]], List[FailedRow]]:
        valid: List[Dict[str, Any]] = []
        failed: List[FailedRow] = []
        # 校验器按模块细分(sheet_kind 只管模板族):费用档(453)不跑 vat_rate_anomaly
        # ——นอกระบบ 不抵扣,票面税率异常无会计后果(2026-07-09 拍板)。
        if self.module.expense:
            from pearnly_core.mrerp.push.xlsx.purchase import validate_expense_history as _validate
        elif self.module.sheet_kind == "purchase":
            from pearnly_core.mrerp.push.xlsx.purchase import validate_purchase_history as _validate
        else:
            _validate = _gen.validate_history_for_sales_credit
        from pearnly_core.express_rules.push import ledger, missing

        for h in histories:
            # 写账前的通用护栏（`tax_documents.ledger_guard`）先于各模块的预检：缺总额不再用「小计 + 税额」顶上照写
            guard = ledger.mrerp_reason(h)
            ok, err_code, _warnings = (False, guard, []) if guard else _validate(h, mappings)
            if not ok and (err_code in LACKING_CODES or missing.items(err_code)):  # 缺东西停下的：把同时缺的几样一次说全，补一趟就能写
                err_code = ledger.mrerp_reason(h, also=self._lacking(h, mappings)) or err_code
            if ok:
                valid.append(h)
            else:
                failed.append(self._fail_row(h, [err_code or "ERR_UNKNOWN_PREFLIGHT"]))
        return valid, failed

    def _result(self, histories: List[Dict[str, Any]], success: List[SuccessRow], failed: List[FailedRow],
                t0: float, xlsx_size: int) -> ImportResult:
        res = ImportResult(total=len(histories))
        res.success = success
        res.failed = failed
        res.elapsed_ms = int((time.time() - t0) * 1000)
        res.xlsx_size_bytes = xlsx_size
        return res
