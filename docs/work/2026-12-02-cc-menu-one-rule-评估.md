# 需求影响评估：CC 业务菜单一套规则（直写 / 代录、ERP / Cowork 共用）

> 只评估、不施工，交主会话审定。今晚分支 `pearnly/cc-home-stock-menu`（4bbe7ab65）只做了最小一步：ERP 新建页带首页选的公司取菜单。
> 证实（带代码位置，基线 origin/main 587b7b06b）与推断分开写。

## 0. 需求原文与理解

- 用户 12-02：「那个缺陷交互逻辑是不是也有问题，不可以先选公司再出对应菜单吗，而且还要匹配得上当前这个账号的功能权限」；
  「所以你觉得如何才符合业务逻辑呢？没选公司就没菜单，还是什么？」「那直写代录是不是都可以用这个逻辑，cowork和erp是不是可以用一套」；
  主会话给的口径用户点头（「可以」）。
- 口径（主会话转达，用户认可）：**没选公司不出业务菜单（只留公司按钮），选了才按「该公司账本种类 × 当前模式（直写 / 代录）× 当前账号功能权限」出菜单；
  只有一家公司的账号自动选上；多家公司必须自己选、不预选上次那家；没选公司仍可直接打字。直写 / 代录一套、Cowork / ERP 一套**（CC 不许两套）。
- 不在范围：菜单的样子（按钮、「更多」）、各业务引导本身的步骤、代录写入目标的判定（`pearnly_express_operator.target`）。

## 1. 现状（四点）

### 1.1 Cowork 首页（证实）

- 有「公司」按钮（`projects.tsx` DraftChin → `company-picker.tsx`），公司实体是 `Cowork Company` 主档（`companies/provider.py`），
  每家有 `adapter`（express / mrerp）与账套；弹窗列「已建主档 + 目录里还没建的账套公司」。
- **菜单与选没选公司、哪种账本都无关**：Cowork 没声明 `pearnly_guide_ledger`（`pearnly_cowork/hooks.py:726-732`），
  `offered_for` / `ledger_of` 回 None → 不过滤（`guided.py:42-59`、`guide/registry.py:65-86`）。只按「模式 + allowed」过滤。
  服务端 `set_business`、`run.start` 也用同一判据，所以不拦。
- **露出来但做不了**（不是报错，是卡住）：readback、vat、recon、pos 只声明 Express，在 MR.ERP 公司或没选公司时照出、能开，
  账套题没有选项（`guided/readback.py:74-99`、`assistant/ledger.py:219-225`）；采购 / 销售没公司时交件被拒（`operator_source.py:384-387`）。

### 1.2 代录（证实）

- 与直写**同一段前端**（`thread.tsx` BusinessMenu，`menuOf(offered, mode)`）、**同一个接口** `businesses`，只取 `operator` 那一列。
- operator 列表来自声明的 `modes`：ERP = 采购、销售、单据；Cowork = 采购、销售、待处理、单据。
- 代录范围的「本地 / 云端 Express / MR.ERP」不在引导声明里表达，写到哪种账本由另一个钩子 `pearnly_express_operator.target` 判
  （ERP 固定 Express，Cowork 按主档 adapter）。代录谁能用由 `pearnly_express_operator.allowed` 判，和引导声明的 `allowed` 是两处。
- 推断：代录新建页没选公司时也出菜单，点表单项会先建对话，而代录建对话要有公司 → 报错开不了。

### 1.3 离「一套规则」差多少

| 目标 | 现状 |
| --- | --- |
| 没选公司 → 无业务菜单 | 没有。ERP 没公司时仍出「三种账本都写了」的项；Cowork 全出 |
| 选了公司 → 账本 × 模式 × 权限 | 过滤机制已共用（声明形状、`registry.menu/fits_ledger/_allowed`、`offered_for`、接口）；ERP 有账本钩子，本地 / 云端 Express 分不出（一律本地）；Cowork 账本一层不生效 |
| 权限 | 共用一处（声明的 `allowed`，按账号判、不分公司，`access.guard.has`）；**缺 allowed 的只有 4 项：ERP 与 Cowork 的采购、销售** |
| 单公司自动选 | 没有（见 1.4） |
| 新建页带公司取菜单 | 今晚分支已做（ERP；Cowork 无钩子所以无差别） |

### 1.4 单公司自动选（证实）

- 页面与服务端都没有：草稿初始是「不挂公司」，所有 `setDraft` 调用都是清空、用户点选或链接带入。
- 现有「只有一家」判断都不在首页、口径各不同：待处理落地（有待处理的公司）、Cowork 写工具 `write_scope.only_company`（全所主档）、ERP 按税号认公司。
- 「一家」按什么算现在没有定论：ERP provider = 本人可见且启用的 ERP 公司（`masters/cc_projects.py`）；Cowork provider = 全所主档、只按录入权限，不按人；
  选择弹窗另含「目录里还没建的账套公司」。

## 2. 建议的一套规则（共用层，产品只声明）

1. **共用层规则**（`pearnly_core/assistant`）：
   - 没有公司（新建页没选、对话没挂）→ 业务菜单为空（`offered_for` 回空；`set_business` / `run.start` 同样拒），页面只留公司按钮，输入框照常可打字。
   - 有公司 → 产品声明的项按「账本种类（产品钩子）× 模式（声明 `modes`）× 权限（声明 `allowed`）」过滤。
   - 判不出账本（钩子出错）→ 不出需要特定账本的项（现在是「不过滤」，偏松）。
2. **单公司自动选**（共用层 + 前端）：新建页草稿为空且「本人可选的公司」恰好一家 → 自动选上；多家不预选。
   「一家」建议统一用 **provider 的 `listing`（本人可用、已建的公司）**，不算目录里没建的账套（那些点了才建）。
3. **产品声明要补**：
   - Cowork：加 `pearnly_guide_ledger`（按对话公司主档 `adapter` 回 `express_local` / `mrerp`，主档不存在回 `none`，没公司回 `no_company`）；
     现有各项 `ledgers` 随即生效（readback / vat / pos 在 MR.ERP 公司上自动不出；recon 声明了 mrerp、可走上传账本，照出）。
     已知项（12-03 审查）：Cowork 公司 `adapter` 必填，主档在但 Express 连接已删 / 停用时仍按本地 Express 出菜单（ERP 此时回 `none`），本分支不改，另排。
   - ERP、Cowork：采购 / 销售补 `allowed`（采购按采购功能、销售按销售功能）。
   - 代录：operator 列表照 `modes` + 账本 + 权限出；代录谁能用（`pearnly_express_operator.allowed`）不变，作为进入代录模式的闸。
4. **前端**：新建页没公司时不画业务菜单；有公司按公司取（今晚已做）；单公司自动选在首页加载公司列表后执行一次。

## 3. 影响

- **用户习惯**：现在没选公司时能直接点采购 / 销售 / 收款等通用项（收款卡里第一步再问公司）。改后要先点公司按钮；单公司账号无感。
  ERP 收款这类「卡里自带选公司」的流程失去从「最近」进入的入口——口径已定，接受。
- **手机首页高度**：没公司时少一排菜单，首页更矮；选了公司后多出一排，与今天对话内一样。键盘贴底（刚修的）不受影响（菜单在输入框上方同一位置）。
- **代录**：没公司本来就发不出（`runtime-provider.tsx` 禁止发送），改后连菜单也不出，口径一致，原来「点了报错」的情况消失。
- **Cowork**：MR.ERP 公司上 readback / vat / pos 不再出现（原来出了也做不了）；recon 可上传账本，照出。
- **服务端防线**：`set_business` / `run.start` 同一判据，旧页面硬交也被拒。

## 4. 上下游、隔离、入口、共用件

- 改到共用件 `assistant`（CC 对话）与 `cc-company-picker`；ERP / Cowork 的引导声明与 hooks。施工时跑 `check-impact.py`。
- 隔离：公司是否能用仍由 provider `allowed` 判（服务端），前端不做唯一防线。
- 入口：CC 网页 / 桌面版 / 手机同一前端；LINE、网页不受影响（不用这套菜单）。

## 5. 文案与官方 UI

- 新增 / 改动文案：0（没公司时只是不画菜单）。若主会话要在没公司时给一句提示，那是新文案，另定。

## 6. 测试与验收

- 单测：共用层「没公司 → 空」「有公司 → 账本 × 模式 × 权限」「钩子出错 → 不出特定账本项」；Cowork 账本钩子；单公司自动选（一家 / 多家 / 零家）。
- 流程：扩今晚的 `erp.cc.home-stock-menu` 为两产品各一条：没选公司无菜单；单公司账号自动选上并出菜单；多公司不预选；选 MR.ERP 公司不出 Express 专属项；
  代录只出采购 / 销售（+ 待处理 / 单据）；没勾某功能看不到；电脑 / 手机两宽度。
- 改了「没选公司能点通用项」的现有流程要同步改（`cc_lib.pickBusiness` 前先 `pickCompany`），施工时列清单。

## 7. 要问主会话 / 用户的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | 「一家」怎么数 | provider 的已建、本人可用公司；不含目录里没建的账套 | 含未建账套的话，「一家」很少成立，自动选几乎不触发 |
| 2 | 判不出账本（钩子出错）时 | 不出需要特定账本的项 | 保持现在「不过滤」会露出做不了的项 |
| 3 | Cowork 采购 / 销售按什么权限 | 按录入（intake）同一功能 | — |

## 8. 工作量（机器耗时）

- 共用层规则 + 前端（无菜单、自动选）+ 单测约 2 小时；Cowork 账本钩子 + 两产品 allowed 约 1 小时；
- 改受影响的现有流程（先选公司）+ 新流程约 1.5 小时；全闸门 + 完整候选离线约 1.5 小时；Flows（GitHub）约 40 分钟。合计约 6–7 小时。

## 9. 主会话审定（12-02）

- 通过。①「一家」= provider 已建、本人可用的公司数（弹窗里没建的账套不算），一家自动选上、多家不预选；② 钩子出错时不出特定账本的项，错误照常上报；
  ③ Cowork 采购 / 销售按录入功能，ERP 采购 / 销售各按自己的功能；服务端同判据拒（防线与菜单一致）。
- 补要求：a) 合入前用真实租户数据核补 allowed 会让多少账号少掉采购 / 销售入口（只读查询见交接 `CC菜单一套规则-生产只读查询.py`，生产由主会话排）；
  b) 同样核 Cowork MR.ERP 公司下有没有人在用 readback / vat / recon / pos；c) 逐入口实测：ERP / Cowork × 直写 / 代录 × 电脑 / 手机 ×
  没公司 / 一家 / 多家 / MR.ERP / 本地 Express / 云端 Express，与 cc-home-stock-menu、cc-keyboard-input 叠在一起验。
- 现有缺陷记录：Cowork 的 readback / vat / recon（及 pos，推断）在 MR.ERP 公司或没选公司时能开，账套题没有选项，卡住不报错。
- 开工：今晚列车合入后从新 main 开分支；之前先写不依赖合入的部分（单测、声明、钩子），不推。
