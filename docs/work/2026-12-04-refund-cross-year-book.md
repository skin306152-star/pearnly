# 跨年退货取错原年度账套（已知问题 #1，2026-12-04，W3）

- 现象：ERP 收银跨年退货（原 HS 在上一年度账套）在 CC 对话 / 代录里准备时，交给 CC 桌面版的 `refund.against_book` 是本对话账套（退货当期那本），
  CC 复制客户档时核出「不是更早年度」→ `REFUND_CUSTOMER_NOT_COPIED` 转人工；同期多本时可能指到别的本。夜间 1:20 定时（不在对话里）按日期，正常。
- 根因：`express/pos_day.py` 的 `_book_path` 调 `target.pick(row, 原单日期, conversation.wanted(row))`，在对话里 wanted 优先于日期；
  而判是否跨年的 `_cross_year` 第一段按日期选，两处不一致。
- 修法：新增 `_original_book`：原 HS 建单时记了本对话账套（`conversation.recorded`）就用那本，没记按原单日期选；`_cross_year` 与 `_book_path` 共用它。退货写进哪本仍按写账准备（本对话账套 → 单上记的 → 日期）。
  CC 桌面版（`dbf_refund.customer_from`）照旧核同一家公司、更早年度，不动。
- 测试：`tests/test_cc_conversation_ledger_erp.py` 新增一条（对话里 / 对话外带单上记账套：原单那本两处都按日期、退货那本按本对话账套；原 HS 记了账套时原单那本取它）；旧代码上失败、修复后通过。
  `test_cc_conversation_ledger_erp.py` 56 项、`test_erp_express_direct.py` 239 项、`test_express_rules_pos_refund.py` 通过；架构检查 PASS。
- 共用件连带回归（`check-impact.py`）：`erp.cc.pos-day`、`erp.cc.pos-refund` 没测到——要真 Express 环境（测试机），本改动只换原年度账套的选法，随照写批真机验收时一并跑跨年退货。
- 回归：照写回归插件 `refund_cross_year`（在 `pearnly/shared-write-refund-1ea298`）。
- code-review medium：同期几本时原单那本应取原 HS 记的账套（已改）；原年度同期几本且没选过时判不出跨年（沿旧，按原单找不到转人工）；共用件入口没测到已登记。

## 真机（窗口5 接手 2，12-04，ERP 车 38fb1f07a 含本分支 05c3ad38a..0a7c2bed3）
- 第 0 步：测试机1 `C:\PearnlyExpress\68EXP\TEST` = 办公室账套服务器上 69EXP 测试套 只读副本，ISPRD 前移一年（2025–2026），SCCOMP 只留 TEST；服务端认成同公司 2025 年度本。
- 第 1 步 通过：原年度小票 SALE-2026-231319（sold_at 2025-12-20）→ 日汇总 PDS-2026-231320（HS）按日期选中 2025 那本，CC 写成 written。
- 第 2、3 步（窗口5 接手 3，12-04，同一 ERP 车，测试机1 CC 1.12.27）：
  - 原年度 HS 重开：小票 SALE-2026-231323（2025-12-21，PN00055 一件 99.00）→ PDS-2026-231324 写进 68EXP\TEST HS681221-001。
    （第 1 步那张 SALE-2026-231319 的物料没有 Express 码，退货报 pos_refund_items_invalid，是测试数据问题，弃用。）
  - 第 3 步（对话外）通过：退货小票 SALE-2026-231325（2026-12-04，退 SALE-2026-231323）→ PDS-2026-231326；载荷 `refund.cross_year = true`、
    `against_book` = 原年度 68EXP\TEST（单上记的本对话账套是新年度那本，仍指原年度）；写入读回新年度那本 SR691204-001：RECTYP 5、
    SONUM HS681221-001、金额 99；STCRD PN00055、RDOCNUM AVGPR、LOCCOD 01、RETSTK Y、数量 1。
  - 客户档从原年度复制这一支没测到：现金客户新年度本来就有（该支由照写回归插件 `refund_cross_year` 覆盖）。
  - 第 2 步（对话内）没走通，卡在对话推送工具，不在本分支改动：
    a) `erp_push_documents` → `api._document` → `company.require_pos` 在公司没开收银时抛错，CC 对用户说成「没找到 / 明细不完整」；
    b) 开了收银后在对话里重推一张停在「要选择」的收银日汇总，回 `choice_needed:refund`，不认已存的选项；对话外 `push.send` 同一张直接写成。
    两条另行登记，不挡本分支合入。
