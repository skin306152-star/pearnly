# 需求影响评估：CC 补齐 ERP 网页动作 · 单据与往来类

> 只评估，不施工；交主会话审定。分支 `pearnly/cc-erp-parity-docs-78a073`（基线 origin/main `9f6555c75`）；**读代码以集成分支 `origin/pearnly/train-1130` `97736a807` 为准**。
> 只读：没起实验栈、没碰测试机、没连生产、没有识别 / 模型花费。路径缩写：`E/` = `apps/pearnly_erp_portal/pearnly_erp_portal/`，`K/` = `apps/pearnly_core/pearnly_core/`，`F/` = `frontend/assistant/src/`。
> 与库存类窗口（cc-erp-stock）的接缝约定：共享笔记「CC补齐ERP-接缝约定（单据往来×库存）.md」（本窗口先写，已通知对方）。

## 审定（主会话 11-30）

- P1 先开工；① CC 里作废 / 修改只对还没写进账本的采购 / 销售单开放（已写进的不列）；② 收银小票退款 / 作废不进 CC，只查询导出；
  ③ 手工新建用「空白票 + 复核卡加行」，Cowork 同样生效。「修改」挪到 P3 与手工新建共用一块。
- 网页上已写进账本的单可作废 / 修改：评估见 [2026-11-30-written-doc-void-评估](2026-11-30-written-doc-void-评估.md)，定照 A（服务端拦 + 「已在 Express / MR.ERP 作废」人工标记），单独一期排在 P3 之后。
- 进度：P1 [供应商 / 客户](2026-11-30-cc-erp-party-guide.md)、P2 [作废 / 打印](2026-11-30-cc-erp-documents-void-print.md)。

## 一屏结论（发主会话的版本）

- **现状比总表好一截**：采购 / 销售识别直写、收款、公司资料笔记、添加公司（从账本添加）、单据维护的导出与删草稿都已是引导卡，
  且都调网页同一个服务端函数。我这边真正缺的是 **四块**：①供应商 / 客户主档；②已提交单据的作废、修改（作废重开）、打印 / 凭证；
  ③手工新建采购 / 销售（不经识别）；④看板、收银查询、公司改资料 / 同步。团队、个人资料、LINE 绑定、电脑**不做引导，只给跳转**（理由见 §2.3）。
- **做法**：全部是现有引导框架里加声明 + 产品函数转调网页同一个 `api_*`；打字只开卡（同收款 11-19 口径），不另写一套。
  供应商 / 客户一份通用「往来对象」引导；看板把 Cowork 的引导函数抽到共用层两产品共用（两边 `work/api.py` 只差 3 行文案键）。
- **分期（4 期，按用得多、依赖少排）**：P1 主档 + 地图对账 → P2 单据作废 / 修改 / 打印 → P3 手工新建 → P4 看板 / 收银查询 / 公司。
  写码约 19 小时、机器跑约 8.5 小时、等人（测试机真写）约 2 次各 1 小时。**不新增识别、模型调用或固定费用。**
- **要定的事（3 条，都给了建议）**：①CC 里作废 / 修改只对「还没写进账本」的单开放（建议是，延续 11-12 / 11-14「作废 / 改已进账本的单先不做」）；
  ②收银小票退款 / 作废不进 CC（建议不进，柜台当面办）；③手工新建采购 / 销售用「空白票 + 复核卡加行」（建议是，要改共用复核卡）。
- **顺带发现（既有行为，不在本次修）**：网页上已写进 Express 的采购 / 销售单可以直接作废或修改，ERP 作废、Express 那张不动且不拦
  （`E/express/push.py:635-663`）；「修改」会再写一张新单 → Express 里新旧两张都在。是否需要处理请主会话定，CC 这边按要定的事①避开。

---

## 0. 需求原文与理解

- 来源：主会话 11-30 任务书（用户 11-30 定主线大推进，分两窗口：本窗口单据与往来类，cc-erp-stock 库存类）；ADR-027 段 3「补齐 ERP」；
  盘点 `docs/work/2026-11-08-erp-cowork-cc-parity-盘点.md` §11；总表 `docs/work/2026-11-12-cc-coverage-matrix.md` 2.9 与 §8；产品地图基线 `scripts/impact/product-map/cc_baseline.txt`。
- 理解：ERP 账号在 CC（网页 / 手机 / CC 桌面版窗口里的同一个对话页）点业务菜单，就能办 ERP 网页上单据与往来类的动作；打字说也能，打字只是把同一张卡打开。
- 不在范围（已定，没发现口径变化）：付款、退货（11-12）；代录做库存与 POS（11-12）；收款（11-14 只在 ERP、只直写，已做完）；
  物料 / 仓库 / 出入库 / 期初 / 在库 / 收发存（归库存窗口）；云端 Express 账本（等 stage 2）；首页计费 / 充值（涉及付款，§2.3）。

## 1. 逐项现状（以代码为证）

记号：**卡** = 有引导卡；**打字** = 有 CC 工具能办；**无** = CC 办不了。权限一栏是网页接口里的判据（`guard.require` → `E/access/guard.py:58`，能力码对勾选项见 `E/access/rules.py:46`）。

### 1.1 采购（`E/purchasing/api.py`）

| 动作 | 网页接口（行） | 权限 | CC 现在 | 缺什么 |
|---|---|---|---|---|
| 识别后录入 | `intake.submit_chat` → `entry.post`（`E/integrations/intake.py:857`） | purchase.write | **卡**（`E/express/cc_guides.py:11`，直写 + 代录） | — |
| 手工新建并提交 | `api_post_purchase` :23、`api_purchase_defaults` :48、`api_purchase_amounts` :62 | purchase.write（`entry.py:128`） | **无** | 不经识别的新建入口（P3） |
| 修改（作废重开） | 同一个 post 带 `amended_from`（`entry.py:172,227`） | 写 | **无** | 已提交单的改（P2）；即总表「ERP 改票面进 CC 第二批」 |
| 作废 | `api_cancel_purchase` :69 → `entry.cancel` :324 | 写 | **无** | P2 |
| 付款 | `api_purchase_payment` :78 | 写 | 无 | **不做**（11-12） |
| 删草稿 | `api_delete_purchase_drafts` :85 | 写 | **卡**（单据 · 删除，`E/express/cc_guide_pending.py:35`，允许卡） | 地图未对账（P1） |
| 附件增删 | `api_purchase_attachments` :92、`api_remove_purchase_attachment` :122 | 写，作废单拒 | 无 | 建议不做（§2.3） |
| 导出 | `api_purchase_export` :129 | 读 | **卡**（单据 · 导出，`E/express/guide_pending.py:234`） | 地图未对账（P1） |
| 代收据 / 预扣税凭证 | `api_purchase_voucher` :139（只限已提交） | 写 | **无** | P2，文件进对话 |
| 打印收货单 | Print Format「Pearnly Purchase Goods Receipt」（`purchase-form.js:291`，入过库才有） | 能读这张单（`E/printing/context.py:49`） | **无** | P2，PDF 进对话 |
| 看 / 查 / 原件 | `purchase_records` 等 | 读 | **打字**（`erp_list_documents` / `erp_document_detail` / `erp_document_original`，`E/express/cc_tools.py:873-958`） | — |

### 1.2 销售（`E/sales/api.py`）

| 动作 | 网页接口（行） | 权限 | CC 现在 | 缺什么 |
|---|---|---|---|---|
| 识别后录入 | 同采购 | sales.write | **卡**（`cc_guides.py:22`） | — |
| 手工新建并提交 | `api_post_sale` :30、`api_sales_defaults` :50、`api_sales_amounts` :62 | 写（`entry.py:156`） | **无** | P3 |
| 修改 | — | — | — | 网页本身没有（销售不带 `amended_from`），CC 也不做 |
| 作废 | `api_cancel_sale` :67 → `entry.py:367` | 写，只限已提交 | **无** | P2 |
| 收款 | `api_sale_payment` :75 / 收款模块 | — | 收款**卡**（`E/collection/cc_guide.py:20`） | 地图「Collection」未对账（P1） |
| 删草稿 / 导出 | `api_delete_sale_drafts` :80、`api_sales_export` :122 | 写 / 读 | **卡**（单据） | 地图未对账（P1） |
| 打印 | Print Format「Pearnly Sales Document」（`sales-form.js:262`） | 能读 | **无** | P2 |
| 附件 | :85、:115 | 写 | 无 | 建议不做 |

### 1.3 往来对象

| 动作 | 网页接口（行） | 权限 | CC 现在 | 缺什么 |
|---|---|---|---|---|
| 供应商 列 / 计数 / 建 / 改（含停用 `is_active`） | `E/purchasing/api.py:254/259/264/269`（实现 `suppliers.py:33,65,82,101`） | suppliers.read / write（= 采购勾选项，别名 `rules.py:112`） | **无**（只有 `erp_party_account_save` 记费用科目，`cc_tools.py:979`） | P1 |
| 客户 列 / 看 / 建 / 改 / 停用 | `E/masters/api.py:143/148/153/159/178`（`customers.py:29,54,69,75,93`） | customers.read（销售或收银）/ customers.manage（客户或销售） | **无** | P1 |
| 税号查询 | `api_lookup_tax`（`E/masters/api.py:164`） | tax.lookup | 共用工具 `pearnly_tax_id_lookup`（`K/assistant/tools.py:101`，打字可查） | 主档卡里调网页同一个 |
| 随单新建对方 | 识别录入时 `entry._supplier` 自动建（`purchasing/entry.py:202`） | 写 | 已在采购 / 销售卡内发生 | 总表第 3 行「✗ ⇢桌 P2」是 CC 桌面版写 Express 主档那一侧，不在本窗口 |

### 1.4 收银班次与小票（`E/cashier/api.py`）

| 动作 | 网页接口（行） | 权限 | CC 现在 | 缺什么 |
|---|---|---|---|---|
| 开班 / 关班 / 收款 | :71 / :88 / `create_sale` | cashier.* + 公司 POS 开关（`guard.py:68`） | 无 | 不做：地图已 `cc_na`（`erp.toml:702`，柜台当面收现金） |
| 当前班次、班次汇总 | :77 / :82 | 读 | **无** | P4 只读 |
| 班次列表 / 导出 | :95 / :100 / :105 | 读 | **无** | P4 |
| 小票列 / 看 / 合计 | :127 / :136 / :155 | 读 | **无** | P4 |
| 小票退款 / 作废 | :142 / :149（已进日汇总的拦，`sales.py:497`） | 写 | 无 | 待定（要定的事②，建议不进 CC） |

### 1.5 任务看板

| 动作 | 网页接口 | 权限 | CC 现在 | 缺什么 |
|---|---|---|---|---|
| 看板 / 卡片全部动作 | `E/work/api.py`（ERP 自有，与 `pearnly_cowork/work/api.py` 只差 3 行文案键） | tasks.use（`E/work/access.py:19,51`）+ 看板成员 | **无**；Cowork 有卡（`pearnly_cowork/assistant/guided/work.py:371`）和 8 个打字工具 | P4；总表把 ERP 看板标「—」（`cc-coverage.toml:422`），口径是「随 ADR-027 段 3」，本次收 |

### 1.6 公司、团队、个人、LINE、电脑

| 动作 | 网页接口 | 权限 | CC 现在 | 缺什么 |
|---|---|---|---|---|
| 公司列表 / 资料 / 团队笔记 | `masters.cc_*` | — | **卡** + 打字（`E/masters/cc_guide.py:34`；`cc_tools.py:241-272`） | — |
| 从账本添加公司（11-13 用户认可：选择窗勾选、自动带主档、显示同步中） | `api_connection_choices` / `create_many` | 能建公司 | **卡**（`masters/cc_guide.py:50`，多选 → `create_many`；结果卡读同步状态 `masters/guide.py:209`） | 总表已 ✅；不另做 |
| 新建公司（只用 Pearnly ERP，不接账本） | `api_create_company`（`E/masters/api.py:42`） | company.manage | **无** | P4 |
| 改公司资料（名称、税号、分店、地址等） | `api_update_company` :85、`api_update_profile` :80 | company.manage | **无**（只改笔记） | P4 |
| 同步 Express / MR.ERP | `express.api.sync_company`、`mrerp.api.sync_company`（`company.js:538,551`） | 管理员 | **无** | P4 |
| 断开 Express | `api_disconnect_express` :91 | 管理员 | 无 | 建议不进 CC（§2.3） |
| 收银终端 / 付款方式设置 | `api_save_company_terminals` / `api_set_payment_methods` | company.manage | 无 | 建议不进 CC（设置表格） |
| 切换当前公司 | `api_set_active_company` | — | 对话选择器换公司即可 | 不适用 |
| 团队 列 / 加 / 改角色 / 停用 / 改密码 | `E/team/api.py:26/32/38/52/46` | 管理员 | 无（设置里只借名单做「全所可用」开关） | 不做引导，跳转（§2.3） |
| 个人资料 | 官方 User 页（地图 `erp.desk.form-user.action.Save`） | 本人 | 用户菜单只有语言 / 设置（`F/assistant.tsx:283-330`） | 不做引导，跳转 |
| LINE 绑定码 / 解绑 | `E/integrations/api.py:9/14/20` | 本人 | 无 | 不做引导，跳转 |
| 电脑与连接 | 共用机器通道 | — | **有**：CC 设置「连接」（`F/components/settings.tsx:144-151`，可移除电脑、按人放行） | — |

### 1.7 总表 / 地图与代码不一致的地方

| # | 记录说 | 代码实际 | 处理 |
|---|---|---|---|
| 1 | 总表 2.9「ERP 网页有、CC 没有：仍缺 36 行」，含采购销售删草稿 / 导出、公司添加 | 删草稿、导出、添加公司、收款都已是卡（见上） | 本评估按实际重算：我这边真缺 **17 个动作**（§1 各表「缺什么」非空且非不做的行） |
| 2 | `cc_baseline.txt` 里 `pearnly-purchase/sales.action.Delete / Export`、`pearnly-sales.action.Collection` 仍是缺 | 已有 `documents` / `collection` 卡（打字入口 `erp_list_documents` / `erp_collection_guide`） | P1 补 `cc = [...]` 删这 5 行 |
| 3 | 盘点 §11「采购付款：缺」 | 11-12 用户定付款先不做 | P1 给 `cc_na` 写依据，删行 |
| 4 | 总表 §8 第 19 行「ERP 看板工具未做 → —」 | 「—」是范围外记号，实际是范围内没做 | P4 施工时改成 todo → done |
| 5 | 盘点 §11「采购修改：在做 P1-2」 | 没有任何 CC 入口；`cc_guide_pending.py` 文件头写「ERP 改票面进 CC 是第二批」 | 归 P2 |
| 6 | 11-28 文档「采购格子 void 显示已取消、待定词」 | 已改成「已作废」（`purchase-fields.js:18`、`sales-fields.js:12`、作废按钮 `trade.void`） | CC 卡里沿用同一组词条 |
| 7 | 基线 45 行里有 `pearnly-home`（计费 / 用量，共用层 `K/public/desk/home.js:44,68`）3 行，不归两窗口任何一方 | — | P1 给 `cc_na`（充值涉及付款；用量看首页），删行 |

## 2. 做法

### 2.1 全部复用现有引导框架（不另写一套）

- 声明：`K/assistant/guide/declaration.py`（`GUIDE_KEYS` :37、`INPUTS` :21、允许卡 `consent` :41）；引擎 `K/assistant/guide/run.py`、菜单 `registry.py:90`；
  ERP 注册 `E/hooks.py:716-721`。前端卡片 `F/components/tool-uis/guide-*.tsx`，业务菜单 `F/components/assistant-ui/thread.tsx:488-546`。
- 每个新业务 = 一份声明（产品 App 里，ADR-009）+ 一个产品函数文件（draft / review / confirm / result），**confirm 只转调网页同一个 `api_*` / service**，
  权限由网页函数自己 `guard.require`，`allowed` 只管菜单显不显示（同 `cc_guide_pending.allowed`）。
- 打字：每份声明的 `tool` 指一个读工具（列 / 查），写入一律经 `pearnly_guide` 开卡（同 11-19「打字收款也开卡」），不新增写入型打字工具。
- 写入：引导确定 = 写入计划内的一步（`K/assistant/write_plan.py`）；凡作废 / 删除 / 停用走 `consent`（只有「拒绝 / 允许」，没有始终允许，`F/.../approval-bar.tsx:20`）。

### 2.2 每项怎么做

| 业务（菜单项） | 形态 | 步骤（卡上问的） | confirm 转调 | 通用件 |
|---|---|---|---|---|
| **往来对象**（一份声明，两项菜单：供应商、客户；或一项菜单先选类型） | 引导卡 + 读工具 `erp_parties` | 类型 → 做什么（查 / 新建 / 修改 / 停用启用）→ 对象（服务端搜索）→ 税号（先查 `api_lookup_tax` 带出名称、分店、地址，可改）→ 其余字段 → 复核 | 供应商 `purchasing.api.api_create/update_supplier`；客户 `masters.api.api_create/update_customer` | **一份产品函数按类型分**，按类覆盖两种主档；停用走允许卡 |
| **单据**（扩展现有 `documents` 卡的「操作」） | 引导卡 | 加三个操作：作废（原因文本 → 允许卡）、修改（采购：交采购引导 `at="review"` 改票面 → 确定 = `post(amended_from)`）、打印 / 凭证（选种类 → 文件进对话） | `api_cancel_purchase/sale`、`entry.post(amended_from)`、`api_purchase_voucher`、原生打印 PDF（`frappe.get_print` 同一个 Print Format） | 清单沿用 `guide_pending.document_options`（服务端搜索翻页）；只列「可以做这个操作」的单（作废 / 修改：已提交且**未写进账本**，见要定的事①） |
| **手工新建**（采购、销售菜单里多一个「手工录入」） | 引导卡 | 建一张空白收单记录（source=cc，没有文件）→ 复核卡填票头与行（**复核卡加「加一行 / 删一行」**）→ 同识别录入后面的判定卡（付款、各行物料 / 仓库 `intake_items`）→ 确定 | 现有 `intake.submit_chat` → `entry.post`（网页同一个） | 判定卡、写入计划、推送全复用；共用复核卡 `guide-review.tsx` 加行是唯一的共用件改动 |
| **看板** | 引导卡 + 读工具 | 同 Cowork 看板卡 | ERP `work.api` | 把 `pearnly_cowork/assistant/guided/work.py` 抽到共用层，按产品取 `work` 包（只 3 处 import），两产品同一份 |
| **收银**（只读） | 引导卡（只读结果）+ 读工具 | 看什么（当前班次 / 班次汇总 / 班次列表导出 / 小票查询导出）→ 范围 → 结果 | `cashier.api` 同名函数 | 结果卡与导出文件进对话沿用收发存报表那张（`E/inventory/guide_card.py`） |
| **公司**（扩展现有「公司资料」卡） | 引导卡 | 加操作：改资料（字段同公司页）、同步 Express / MR.ERP；「添加公司」卡加一项「新建（不接账本）」 | `api_update_company/profile`、`express.api.sync_company` / `mrerp.api.sync_company`、`api_create_company` | 同 |

### 2.3 不放进 CC 的（给理由与替代）

| 动作 | 理由 | 替代 |
|---|---|---|
| 团队（加人、改角色、停用、改密码） | 管理员低频设置，涉及他人账号与密码；CC 不经手密码（盘点 §11） | 地图写 `cc_na`；CC 里问到时回一句并带网页团队页链接 |
| 个人资料、LINE 绑定 / 解绑 | 本人设置；语言已在 CC 用户菜单；LINE 绑定要在手机 LINE 里扫 / 输码，网页页面本身就是最短路径 | 同上，链接到个人页 / LINE 绑定页 |
| 附件增删 | CC 里发文件就是交票；给已提交单补附件极低频，进 CC 会和「交票」混淆 | `cc_na`，单据页办 |
| 断开 Express、收银终端 / 付款方式设置 | 设置表格 / 危险设置，低频 | `cc_na`，公司页办 |
| 首页计费 / 充值 | 涉及付款（安全规矩） | `cc_na` |
| 收银开关班、柜台收款 | 已 `cc_na`（`erp.toml:702`） | — |

跳转链接：CC 回复里给网页路由链接即可（`/app/pearnly-team` 等），不新增卡片类型。施工时核一次 CC 桌面版窗口里点链接是否用系统浏览器打开（CC 桌面版现有外链行为）。

## 3. 已定口径逐条对照

| 口径 | 怎么满足 |
|---|---|
| 引导式为主、对话为辅（11-14） | 每项先有卡；打字只开同一张卡 + 读工具 |
| 直写与代录一套（11-14） | 单据类声明 `modes` 照现有采购 / 销售 / 单据（直写 + 代录）；代录不做的（主档、看板、收银、公司）只开 `chat`，同 Cowork 公司资料 / 看板 |
| 写入只走写入计划；删除 / 作废加允许卡、不做始终允许 | 确定即写入计划内一步；作废、删草稿、停用对象走 `consent`；框架本来没有始终允许 |
| 要人定的事用卡片问、不拒绝 | 缺字段、税号查不到、单据不能作废的原因都在卡上问或在结果卡写原因，不拒绝整件事 |
| 识别后先复核再写（11-09）与「写错单不做原生作废」 | 手工新建同样经复核卡；**作废只作废 ERP 单**，不在 Express / MR.ERP 原生作废（与 11-09 一致）；已写进账本的单 CC 不给作废 / 修改（要定的事①），避免 ERP 作废了账本还在 |
| 单据作废统一「已作废」（11-28） | 卡上动作用 `trade.void`、结果用 `trade.state.void`、原因用 `trade.voidReason`，与网页同词条，不新造 |
| 权限按勾选功能（11-14） | confirm 调网页函数，`guard.require` 在服务端拦；菜单 `allowed` 用同一个能力码 |
| 四语齐全 | 新词条进 `E/i18n/messages.tsv` 四语；`check-cc-guides.py` 拦允许卡四语不齐 |
| 图标一律 SVG | 菜单图标从 `declaration.py:33` 白名单（lucide SVG）取；新图标（如 `users`、`printer`）同提交加白名单与前端图标表 |
| 新文案简短官方、会计用词参考 MR.ERP；改已有先列清单 | 动作与字段名全部沿用网页已有词条（「作废」「代收据」「预扣税凭证」…）；只新增 `guide.business.* / guide.open.* / guide.step.*`；不改已有文案；跑 `check-copy.py --report` |
| Express / MR.ERP 不拦的我们不拦、推送不查重 | 手工新建走 `submit_chat`（`allow_duplicate=True`）；不加任何查重拦截 |
| 只写对话选中的账套 | 新建单据走现有推送，带本对话账套（`conversation.for_session`）；主档、看板、收银不写账本 |
| ERP 采购单 = 已付 + 到货，没有采购订单（10-28） | 手工新建只给网页同样的单据种类（`purchasing.contracts.landing_kind`），不出现采购订单 |

## 4. 上下游与各入口

- **ERP 网页**：不改页面、不改接口；CC 调同一组函数，数据完全一致。
- **LINE**：不涉及（LINE 收单 / 收款流程不变）。
- **CC 桌面版**：载荷不变，不发新版。手工新建的单推送与识别录入同一条写账路。
- **Express 本地 / MR.ERP**：手工新建的单照规则排写账；新建往来对象只在 ERP，第一次随单推送时由现有 `link_party` 挂码（同网页）。作废只动 ERP。云端 Express：等 stage 2，声明的 `ledgers` 照现有写三种，来源占位不变。
- **Cowork**：只有看板引导函数抽共用层会碰到 Cowork（行为不变，回归 Cowork 看板卡流程）；复核卡加行对 Cowork 采购 / 销售复核卡同样生效（共用件，回归两产品）。
- **手机宽度**：全部用现有卡片组件；每个新流程跑电脑 + 手机两档（375）。
- **共用件**（`scripts/impact/shared-parts.toml`）：`assistant`（:481，引导引擎 / 复核卡）、`erp-printing`（:311，打印取 PDF）、`erp.page.purchase / sales / suppliers / company`（新调用方登记）、`exports`（:277）。施工时 `check-impact.py` 出清单逐入口实测。

## 5. 分期

估时口径：写码 = 我写的时间；机器 = 闸门 + 候选离线 + 页面流程；等人 = 测试机真写要排队的人工时段。

| 期 | 动作 | 主要文件 | 测试 | 写码 | 机器 | 等人 |
|---|---|---|---|---|---|---|
| **P1 往来对象 + 地图对账** | 供应商 / 客户：查、新建（税号带出）、修改、停用启用；地图对账：Delete / Export / Collection 补 `cc`，付款、团队、个人、LINE、附件、首页、断开 Express 等补 `cc_na`（基线约 −18 行） | 新 `E/masters/cc_guide_party.py`、`E/masters/guide_party.py`、读工具进 `E/masters/cc_tools.py`；`E/hooks.py`；`E/i18n/messages.tsv`；`scripts/impact/product-map/erp.toml`、`cc_baseline.txt`；`cc-coverage.toml` 加行 | 离线：`tests/test_erp_party_guide.py`（成功、税号查不到、无权限拒、停用允许卡、别家公司隔离）；流程 `erp.cc.guide.party`（电脑 / 手机） | 4 h | 2 h | 0 |
| **P2 单据作废 / 修改 / 打印** | `documents` 卡加作废（允许卡）、采购修改（作废重开）、打印收货单 / 销售单、代收据 / 预扣税凭证进对话 | `E/express/cc_guide_pending.py`、`E/express/guide_pending.py`、`E/express/guide_documents.py`（P: 改票面进复核） | 离线：作废只列未进账本的已提交单、原因必填、权限拒、修改后原单「已作废」新单提交；流程 `erp.cc.guide.documents-void`、`-amend`、`-print` | 5 h | 2 h | 1 次（测试机 TEST 账套：修改后新单真写进 Express 一张，读回） |
| **P3 手工新建采购 / 销售** | 空白票 → 复核卡加行 → 判定卡 → 确定 | `E/integrations/intake.py`（空白记录）、`E/express/guide_documents.py`、`E/express/cc_guides.py`、共用 `F/components/tool-uis/guide-review.tsx`、`K/assistant/guide/documents.py` | 离线 + 流程 `erp.cc.guide.purchase-manual`、`sales-manual`；共用件回归 Cowork 采购 / 销售复核卡流程 | 5 h | 2.5 h | 1 次（测试机真写采购、销售各一张） |
| **P4 看板 / 收银查询 / 公司** | 看板引导抽共用层；收银只读（班次、小票、导出）；公司改资料、同步 Express / MR.ERP、新建公司 | 新 `K/assistant/guided_work.py`（由 Cowork 迁来）、`pearnly_cowork/assistant/guided/work.py` 改薄、`E/work/cc_guide.py`；新 `E/cashier/cc_guide.py` + `guide.py`；`E/masters/cc_guide.py`、`E/masters/guide.py` | 离线各一份；流程 `erp.cc.guide.work`、`cowork.cc.guide.work`（回归）、`erp.cc.guide.cashier`、`erp.cc.guide.company-edit` | 5 h | 2 h | 0 |

合计：写码约 19 h、机器约 8.5 h、等人 2 次。每期独立分支、独立合入；每期合入前跑 code-review（medium）。

**与库存窗口会撞的文件**：`E/hooks.py`（引导 / 工具注册）、`E/i18n/messages.tsv`、`scripts/impact/cc-coverage.toml` 与总表生成段、`cc_baseline.txt`、`erp.toml`、`shared-parts.toml`、`declaration.py` 图标白名单与前端图标表。约定：只追加、推前变基、后合入方 `check-cc-coverage.py --write` 重生成。
**共用件改动**：P3 的复核卡加行、P4 的看板抽共用层——施工前在接缝约定文件登记、同一时间只一个窗口改。库存窗口若也要复核卡加行（例如出入库），由先开工的一方做、另一方复用。

## 6. 成本

- 不新增识别、不新增模型调用（引导卡不走模型；打字开卡是现有对话的一轮）、不新增固定费用、不新增存储（打印 / 导出文件同现有导出进对话）。
- 测试：离线与本机实验栈零费用；测试机真写 2 次，不花识别费（手工新建与修改都不识别）。

## 7. 要定的事

| # | 问题 | 建议 | 不定的影响 |
|---|---|---|---|
| 1 | CC 里的作废 / 修改，是否只对**还没写进账本**的采购 / 销售单开放？（网页现在不拦：已写进 Express 的单 ERP 能作废，Express 那张不动；修改会在 Express 再写一张新单） | **是**。延续 11-12 / 11-14「作废 / 改已进账本的单先不做」与 11-09「写错单不做原生作废」；已进账本的单卡上不列，问到时回一句「已写进账本」并给单据页链接 | P2 无法定清单口径 |
| 2 | 收银小票的退款 / 作废要不要进 CC？ | **不进**。柜台当面退钱、已进日汇总的网页本来就拦；CC 只做班次 / 小票查询与导出 | P4 范围 |
| 3 | 手工新建采购 / 销售是否做成「空白票 + 复核卡加行」？（要改两产品共用的复核卡，Cowork 复核卡也会多出加行 / 删行） | **是**。一套复核卡、一套判定卡、一套写入路；不另做表单引导 | P3 做法 |

另请主会话知悉（不需用户定，除非要修）：网页「已写进 Express 的单可作废 / 修改且不拦」这个既有行为，是否另开一项处理。
