# 需求影响评估：新建物料时的「允许负库存」选项（12-17）

状态：**只读评估，未施工**。基线 `origin/main` = `04b5f05a4`；分支 `pearnly/allow-negative-stock-7c22d2`（只有本文件）。

## 0. 需求原文与理解

用户 12-17：「涉及到写入第三方 erp 时，需要新建物料的地方，在 exp 录入一个物料时，有个选项（允许负库存），选后这个物料就允许负库存，
我们这个要同步有这个选项，如果勾了新建后要同步过去……只有触发新建物料才有这个选项」。

理解：凡是我们的流程会在 Express 里**新建库存物料**的地方，新建那一题下面给一个「允许负库存」勾选；勾了，建进 Express 的物料
`STMAS.NEGALLOW` 就是 `Y`。选已有物料、记费用、服务 / 非库存行不出现。MR.ERP 见第 2 节（物料上没有这一项）。

## 1. Express 原生证据（已有实录 + 本次本机只读抽样）

| 项 | 结论 | 证据 |
|---|---|---|
| 界面名 | 物料主档（菜单 4 → 2「รายละเอียดสินค้า」）第一页「**ส/คติดลบได้?** [ Y, N, A ]」，1 位输入格 | `2026-11-12-cc-guided-entry-express-coverage.md` 9.5 节（69EXP\TEST 界面实看）；`docs/reference/express-operator-playbook.md:161` |
| 字段 | `STMAS.NEGALLOW` C(1)：`Y` 允许；`N` 不允许；空 = 跟账套；`A` 没测过（174 万件原生物料里一次没出现） | `companion/src/companion/table_specs.py:149`；覆盖表 9.3 节 |
| 账套级 | `ISINFO.NEGALLOW`（库存设置第 9 项「ยอดคงเหลือสินค้าติดลบได้」）、`NEGAUTH`（第 10 项，要批准级别）、`CHKNEGLEV`（第 11 项，0 全仓 / 1、2 按仓） | `2026-10-25-express-native-rules.md` 2.1 节 |
| 新建时的默认值 | **Express 没有固定默认**：点「新建」把当前显示的那条物料带出来当底稿，「ส/คติดลบได้?」照那一条的值带出 | 覆盖表 9.5 节（点新建后取消，没存） |
| 实际约束 | 物料级盖过账套级。物料 `Y`：只弹 605「ยอดสินค้าคงเหลือติดลบ」提醒，照存，仓可变负。要查的品（物料 `N`，或物料空 / A 且账套 `N`）：`CHKNEGLEV` 1/2 录行即弹 4224 拦（界面层，行进不去）；0 保存时弹 4091 拒存。账套「要批准」时弹 4092 要审批人 | `2026-10-25-express-native-rules.md` 2.2–2.3 节表格（服务器测试账套实录）；`2026-11-18-stock-express-parity.md:418-424` |
| 拦在哪层 | **只在 Express 界面**（录行 / 保存时）；DBF 数据层不拦。我们直写 DBF 时由 CC 桌面版 `stock_guard` 照同一判法自己拦 | `companion/src/companion/stock_guard.py:1-20` |
| 原生分布（S 盘 1033 本 + T 账套 + 服务器副本） | 账套不许负库存 39.4%；物料级 空 64.7% / **N 29.7%** / Y 5.7%；`NEGAUTH` 非空 22.5% | 覆盖表 9.3 节（测试机上跑过的只读统计） |
| 同一账套内是否一致（本次补，本机快照小样本） | 高度一致，跟着账套走：T9GIS（账套 N、要批准 5）**N 1947 / Y 146**；70EXP\test 类快照（账套 Y）**空 161 / Y 14**；69EXP\TEST（账套 Y）全 Y（2 件）；sincer 快照 空 34 / Y 6 | `~/pearnly-devtools/` 下 7 份 STMAS 快照，脚本只读 |

**没查到 / 要测试机原生实录（由主会话排）**：

1. 62 套 / 101 本语料里「**同一账套内**物料 NEGALLOW 多数值占比」的完整分布（本机没有语料副本；测试机只读跑约 30 分钟机器）。
2. 新建物料**保存后**「ส/คติดลบได้?」写进 STMAS 的确实值：手填 Y / N / 留空三次各存一件，读回 STMAS（证明界面勾法与字段一一对应；
   之前只看过、没存过）。测试账套随便写（69EXP\TEST 或 C 盘 T9NIEXCP）。
3. 用我们直写建出的物料（NEGALLOW = Y / N / 空各一件），在 Express 原生界面打开物料主档看「ส/คติดลบได้?」显示是否一致，并各录一张超卖销货单看 605 / 4224 / 4091。
4. `A` 的含义（优先级低：原生没人用）。

## 2. MR.ERP

- **没有物料级设置**：`tbl_stkmas` 无此列；只有账套级「ตั้งค่าระบบสินค้า」的「อนุญาตให้สินค้าติดลบ」（`tbl_stksetup.negative`，1 允许 / 2 不允许）
  （`~/mrerp-source/stderp2020.sql`、`src/stksetup/stksetupform.php:104`）。
- 我们建物料走 xlsx 导入 `impstkmas`（29 列，`mrerp/push/xlsx/product.py`），模板里也没有这一列；账套级设置我们只读不写（`mrerp/master_export.py:248` → ERP 出库提交前 `mrerp.stock.check_negative`）。
- **结论**：MR.ERP 目标的新建物料**不出这个选项**（没有能同步的去处）。

## 3. 现状：已有的、缺的

**已有（不用重做）**：

- CC 桌面版直写：载荷 21 明细行键 `negallow`（空 / Y / N）已收已写——进货 `stock_purchase.py:165`、销货 `stock_sale.py:316`、
  代录建档 `express_operator/masters.py:166,215` 都传到 `product_master.ensure_stock_item(negallow=…)`（`product_master.py:919-975`）；
  不给就**留空 = 跟账套**（G-B6，11-12 定稿，以前写死 Y 已改掉）；已有物料一个字节不改。销货 `stock_guard` 认行上的 `Y`（不核）/ `N`（核）。
- 服务端载荷键：`express_rules/push/common.py:256`、`express_operator/contracts.py:98` 都列了 `negallow`；带了自动盖载荷 21。
- 判题纯函数 `express_rules/push/book_questions.py`（11-16）：销售随单新建、账套不许负库存时出「设为允许负库存 / 这张先留下」一题。
  **但它没有接进任何入口**（全仓只有测试引用它；提交说明「not wired into choices.resolve yet」）。

**缺的**：没有任何入口会把 `negallow` 放进载荷——今天所有新建物料都是「留空 = 跟账套」，用户在我们这边没有地方勾。
另外 ERP 出入库 / 调整 / 调拨（载荷 6 / 15，`dbf_stock.py:532`、`dbf_transfer.py`）建档时**不传** `negallow`，CC 桌面版这条路要补。

## 4. 会触发「在 Express 新建库存物料」的入口（共 11 处：Cowork 6、ERP 5）

「新建」的值在共用层都是 `choices.NEW = "__new__"`（存货题 `kind = item`），CC 写时按品名 `ensure_stock_item` 建档。

| # | 产品 × 入口 | 现在怎么出「新建」 | 代码位置 | 人在不在场 |
|---|---|---|---|---|
| C1 | Cowork 网页提交弹窗（整批提交逐张弹 / 复核页红条） | 存货题下拉含「新建（按票面）」，今天预选（ask-redo 改成不预选） | `pearnly_cowork/public/desk/targets.js`（`item.current \|\| item.preselect`，约 389 行）← `choices.resolve` 596–630 | 在 |
| C2 | Cowork 复核页逐行 | 行上声明库存 / 选存货 | 同上，写进 `push` 记忆 | 在 |
| C3 | Cowork LINE 按行追问 | [全部新建存货] [逐项 → 新建存货] | `pearnly_cowork/line/items.py:159-190`、`push/application/line_items.py` | 在（LINE） |
| C4 | Cowork CC 引导卡 | 存货题选项「新建」 | `write_precheck/guide.py:57` → `frontend/assistant/src/components/tool-uis/guide-inputs.tsx`、`guide-card.tsx` | 在 |
| C5 | Cowork 代录（CC 操作 Express 界面） | 同 C4 的答案；代录前 CC 先用 DBF 建档 | `express_operator/masters.py:166,215` | 在（开始前） |
| C6 | Cowork 文件夹 / 定时任务 | 任务默认项「存货：新建 / 遇到时问」 | `folder_intake/contracts.py:54`、`assistant/guided/folder_task.py:39`、`frontend/assistant/src/components/scheduled-tasks.tsx` | **不在**（默认新建时） |
| E1 | ERP 网页采购 / 销售提交前 Express 弹窗 | 物料题含「新建」（行上 ERP 物料没有这本账套的 Express 编码时，`prepare.py:73-79` 清码交品名） | `pearnly_erp_portal/public/desk/transactions.js:168` 起 | 在 |
| E2 | ERP LINE 按行追问 | [全部新建并入库] [逐项 → 新建并入库 / 出库] | `pearnly_erp_portal/integrations/line_items.py:300,471` | 在（LINE） |
| E3 | ERP CC 引导卡 / 代录 | 同 C4 / C5 | `express/precheck.py`、`express/operator.py` | 在 |
| E4 | ERP 出库 / 入库 / 物料调整 IA（含盘点生成的调整单）/ 调拨 | 物料题（主题 `stock\|<ERP 商品>`）选新建 → 行标 `new_ok`，载荷 15 | `express/stock_entry.py:1-30`；CC `dbf_stock.py:509-535`、`dbf_transfer.py:19` | 在 |
| E5 | ERP 盘点扫到未知码就地新建 | 只建 **ERP 商品**；写 Express 时走 E4 的物料题 | `erp_stock_count` | 经 E4 |
| — | ERP 自己的物料主档 | **不往 Express 推**（主档只 Express → ERP 单向，`express/masters.py`），不算入口 | — | — |
| — | POS 按天录（Cowork 导出 / ERP 收银日汇总） | 一天一张 HS 汇总，**没有明细物料**，不建物料 | `express_rules/contracts/pos.py` | — |
| — | 周期制账套 / 非库存品 / 记费用 / 服务行 | 不建库存物料（服务品建档不是 `ensure_stock_item`），**不出选项** | `choices.py:597-608` | — |
| — | MR.ERP 目标（Cowork / ERP） | 物料上没有这项（第 2 节），**不出选项** | — | — |

另：静默新建（没有题、按名对不上就建）——Cowork 整批声明库存、旧记忆值 `__new__`、文件夹默认新建时，CC 照名建档。这几处同样适用「默认值」规则（第 5 节②）。

## 5. 方案

① **放哪、怎么显示**：只在存货题的值是「新建」时，紧跟这道题下面出一个原生勾选框「允许负库存」；选已有物料 / 记费用 / 服务行时不显示。
- 网页（C1、E1、E4）：Frappe Dialog 里存货字段后加一个 `Check` 字段，`depends_on` 该存货字段 = `__new__`（官方写法，不自画）。
- CC 引导卡（C4、E3、C5）：存货题选了「新建」后在同一题里出 `components/ui` 的勾选框（标准组件）。
- LINE（C3、E2）：见第 12 节问题 2。

② **默认值**（要主会话定，见第 12 节问题 1）：
- 甲：**留空 = 跟账套**（今天的行为）。框显示的勾否按账套能不能卖成负数（账套 `NEGALLOW ≠ N` 且 `NEGAUTH` 空 → 勾）；人不动它写空，
  动了写 `Y` / `N`。依据：原生 65% 是空；不替账套改规矩。
- 乙：**照这本账套库存品的多数值**（多数是空的话同甲）。依据：Express 原生新建是把当前那条物料的值带出来，结果就是账套多数——
  本机样本 T9GIS 93% 是 `N`、其他账套几乎全空 / Y；乙最贴近会计在 Express 里手工新建的结果。**我建议乙**。
  代价：Cowork 心跳目录今天不带物料的 `negallow`（`cc_desktop/wire/report_rules.py:85-89` 只收 code / name / kind / account / income），
  要 CC 桌面版目录多报一个「本账套库存品 NEGALLOW 多数值 + 账套 NEGALLOW / NEGAUTH」（ERP 的整套主档读回已带，`express_masters.py` 9–15 行）。

③ **一张票多行、同名并题**：存货题本来按「方向 × 对方 × 品名」一题（同名多行并成一题），勾选随题一个；写进载荷时同名各行都带同一值。
一次多件新建 → 每件一个勾选，互不影响。

④ **记不记住**：不另记。物料建出来后就是「已有物料」，以后不再出现这个选项；默认值每次按账套现状算（乙）。不做「按账套记住上次勾法」，避免第二件被第一件的答案带偏。

⑤ **无人在场**（C6 文件夹 / 定时、静默新建）：用第 5 节②的默认值（甲：空；乙：账套多数值），不停、不问。

⑥ **写入层**：答案进 `choices.resolve` 的 `applied`（如 `applied["negallow"] = {品名: "Y"/"N"}`），映射器给对应新建行加 `negallow`；
CC 桌面版直写 / 代录已认（载荷 21）。ERP E4 的载荷 6 / 15 要 CC 补：`dbf_stock` / `dbf_transfer` 建档时传 `negallow`，载荷版本照 `finalize_payload` 规则盖新号、旧版诚实拒收。
销货新建行勾了 `Y`：`stock_guard` 已按 `Y` 不核，账套不许负库存也能写（同 Express：物料 Y 盖过账套，只提醒不拦）。
**`book_questions` 那道「设为允许负库存 / 先留下」题由本勾选取代**（勾 = 允许；不勾而账套不许 → CC 照旧停 `STOCK_INSUFFICIENT` 进待处理），不再另接。

⑦ **写后读回**：CC 回执 `meta.new_masters` 的物料行今天只带 code / name / kind；补带写入的 `negallow`，服务端读回核对「这次新建的行值 = 载荷值」，
不一致记失败原因（同对方读回的做法）。下一次定时 / 整套主档读回自然带上。

⑧ **ERP 物料档要不要存**：建议**不加**。ERP 商品的 Express 字段照「Express 为准、ERP 里锁住」镜像；要显示可在之后把 `NEGALLOW` 加进镜像字段只读展示，不在 ERP 改、不反推 Express（主档单向）。ERP 自己的出库拦不拦负库存另有 `inventory/stock.py:96` 的 `allow_negative`，与本项无关。

⑨ **文案**（新增，四语；沿用 Express 原叫法「ส/ค ติดลบได้」与 MR.ERP「อนุญาตให้สินค้าติดลบ」）：

| 键 | 中文 | English | ไทย | 日本語 |
|---|---|---|---|---|
| `express.item.negallow` | 允许负库存 | Allow negative stock | อนุญาตให้สินค้าติดลบ | マイナス在庫を許可 |

只一个勾选标签，不加说明文字。LINE 若走问题 2 的乙，按钮标签复用这一条（≤20 字）。

## 6. 隔离、权限

答案随单据走，不跨公司；默认值只读本账套目录。权限不变（谁能答存货题谁能勾）。

## 7. 共用件与连带回归

改到登记的共用件：`express_rules/push/choices.py`、`mapper`、`write_precheck/guide.py`、`line_ask`（若 LINE 加题）、CC 桌面版写入（`product_master` 不动，`dbf_stock` / `dbf_transfer` / 回执 / 目录要动）。
按 `scripts/check-impact.py` 出清单逐入口实测：C1–C6、E1–E4。

## 8. 成本

零常驻花费；Cowork 目录多报几个字符。

## 9. 作废 / 追溯

作废单据不删 Express 物料（同今天）；物料的 NEGALLOW 之后由会计在 Express 里改，我们不回改。

## 10. 与在途分支的交叠

- **ask-redo**（`pearnly/ask-redo-83c24d`，停在 54a7037b1，未合入）：重做存货题显示（题名「选择商品 · 品名」、存货题不预选、销售不给「记费用」）。
  本项的勾选要叠在它的弹窗 / 引导卡 / LINE 新样式之后，**等它合入再施工界面部分**；共用层写入（⑥⑦）和 CC 桌面版可先做。
- 同批文件还被 `opv-merge`、`party-from-master-1215` 改（ask-redo 文档第 170 行已列）：施工前变基核对。
- CC 桌面版：要改（`dbf_stock` / `dbf_transfer` 传值、回执带 `negallow`、乙方案的目录报数），**随 1.12.28**。

## 11. 测试与验收

- 单测：`choices` 新建题带勾选 → `applied` → 载荷行 `negallow`；未选新建不出；同名并题；默认值甲 / 乙；载荷版本。
- CC 桌面版：`dbf_stock` / `dbf_transfer` 新建传 Y / N / 空；回执带值；`test_companion_contract.py` 两边常量一致。
- 离线 62 套回归：新建物料行 NEGALLOW 按载荷写、已有物料不变。
- 真 Express（测试机，要主会话排）：直写各建 Y / N / 空三件 → Express 物料主档原生界面看「ส/คติดลบได้?」显示一致 → 各录一张超卖看 605 / 4224；
  代录建一件同样看。网页 / CC / LINE 各入口从勾选到读回走一遍。

## 12. 要主会话 / 用户定的事

| # | 问题 | 我的建议 | 不定的影响 |
|---|---|---|---|
| 1 | 勾选默认值：甲「留空跟账套」/ 乙「照本账套库存品多数值」 | 乙（最像 Express 原生新建；要 CC 目录多报一项） | 甲在 T9GIS 这类账套会建出与原有九成物料不同口径的新品 |
| 2 | LINE：甲 不加题，用默认值、卡片行标「新建 · 允许负库存」；乙 选「新建」后追加一题 [允许负库存] [不允许] | 甲（不加步骤；要改的进网页 / CC） | 乙每件新物料多点一下 |
| 3 | 不勾时写 `N` 还是写空 | 人动过就写明值（勾 Y / 不勾 N），没动写默认值 | 写空在账套允许时等于允许，和「没勾」字面不符 |
| 4 | ERP 物料档是否只读显示 Express 的这个值 | 暂不加 | 无 |

## 13. 工作量（机器小时）

| 项 | 小时 |
|---|---|
| 共用层：存货题带勾选、`applied` → 载荷行、默认值计算、读回核对 | 3 |
| Cowork 网页弹窗 + ERP 网页弹窗 + ERP 出入库物料题（Frappe `Check` + `depends_on`） | 3 |
| CC 引导卡 / 代录（frontend/assistant） | 2 |
| LINE（问题 2 甲：卡片标签） | 1（乙 2.5） |
| 文件夹 / 静默新建用默认值 | 0.5 |
| CC 桌面版：`dbf_stock` / `dbf_transfer` 传值、回执带值、目录报多数值，契约测试 | 3 |
| 四语词条、check-copy、产品地图、闸门、code-review、离线回归 | 3 |
| 测试机真 Express 验收（含第 1 节四项实录） | 2 |
| **合计** | **约 17–19** |

顺序：第 1 节实录（测试机）→ 共用层 + CC 桌面版（1.12.28）→ 等 ask-redo 合入 → 各入口界面 → 逐入口实测 → 合入。

## 14. 施工进度（12-17，主会话审定后先做不依赖用户答复的部分）

主会话定：第 3 条按建议（人动过写明值，没动写默认值）；第 4 条 ERP 物料档暂不加；默认值甲 / 乙与 LINE 加不加题待用户答，先做成一处可切换。

已做（分支 `pearnly/allow-negative-stock-7c22d2`）：

- 共用层 `express_rules/push/new_item_negallow.py`：答案（类 `negallow`，归类键同存货题 `item_subject`）→ 值；默认口径 `DEFAULT_POLICY`
  （`FOLLOW_BOOK` 甲 / `BOOK_MAJORITY` 乙，当前甲）、LINE 是否另问 `LINE_ASKS`（当前否）都只在这一处切换。
- `choices.resolve` 判出随单新建的库存物料（选了「新建」，或没对照、名字对不上库存品），放进 `applied["negallow"]`；`apply_to_payload`
  只写到没有存货码的库存行，`finalize_payload` 盖 21。默认甲时不带键，载荷与以前一样。
- ERP 出入库 / 调整 / 调拨（`express/stock_entry.py`）：选新建的行带 `negallow`，载荷盖 **25**（新号，`STOCK_NEGALLOW_PAYLOAD_VERSION`）。
- CC 桌面版（随 1.12.28）：`dbf_stock` / `dbf_transfer` 建档照写 `negallow`，取值只收 空 / Y / N；新建行负库存判断认物料自己的值（Y 不停、
  N 照停，同销货 `stock_guard`）；支持载荷 25；写成回执 `meta.new_masters` 的库存品行带建出的 `negallow`。
- 载荷号与 7-11 缺口线的约定（12-18 主会话定）：**25** 归本项，只用于库存单（OU / JU / PI / TK / RL）里人选了新建的存货行带 `negallow`；
  **26**（`SERVICE_CHOICE_PAYLOAD_VERSION`）归 7-11 缺口线，只用于销售单（IV / HS）里非库存服务行带 `item_choice`。同一张单不会同时出现这两样；
  销售单上的 `negallow` 仍属引导键 21。桌面版两段逻辑各认各的键，不靠版本号互相判断。本项先合入；支持的版本列表并入 26、把最高支持版本改为 26、
  测试里写死的上限一并改掉，都由 7-11 缺口线在它合入时完成。
- 合入前审查（12-18，code-review medium）修了三处：① ERP 收单只对写 Express 的公司问（`line_items.asks_negallow`：接 Express 且不接 MR.ERP）；
  MR.ERP、没接账本的公司 LINE 不出这一题，CC 引导卡的「ERP 物料」题标 `no_negallow`（共用契约 `write_precheck.contracts.NO_NEGALLOW`，
  引导卡照带、前端不出勾选、展开与交回都不认）；② Cowork LINE 在「选已有」搜过再点「新建」，搜索那一步随这一行收起，不串到下一行；
  ③ 勾选记不记住同它那道存货题（只管这一张的不记）。
- 写后读回：服务端拿回执新建物料行比载荷要的值（`new_item_negallow.mark_verify`），不符记推后核对不符项 `negallow`
  （Cowork `push/native/service._written_check`、ERP `cc_desktop/jobs._verify`），只记不拦。目录净化（`report_rules`）收物料的 `negallow`。
- 测试：`tests/test_express_new_item_negallow.py`（进 CI）、`test_erp_express_direct`、`test_companion_contract`（25 两端同号）、
  CC `test_dbf_stock` / `test_new_masters` / 载荷版本相关。

未做：各入口界面（等 ask-redo 合入）、答案的存取入口（界面随之）、Cowork 心跳目录报物料 `negallow`（只在选乙时需要）、测试机实录
（步骤见共享笔记「允许负库存-测试机步骤-1217.md」；① 语料只在测试机，脚本「允许负库存-语料统计.py」）。

## 15. 用户定稿（12-17，经主会话转达）与改动

用户原话：「我倾向涉及到新建的是否运行负库存由用户自由决定，我们系统不决定」；并确认「没勾就留空跟账套」。据此定死（不再做可切换）：

1. **勾了写 `Y`；没勾 / 没答 / 无人在场都不写**（留空 = 跟账套总设置，同今天）。系统不预勾、不按账套多数推（乙作废）、不主动写 `N`。
   答案记 `Y` / `N`（`N` = 人看过、没勾，只用来判「问过了」），只有 `Y` 进载荷。
2. 凡人在场、触发新建的入口都让人定：网页 / CC 引导卡 / 代录是「新建」下面的原生勾选框（默认不勾，等 ask-redo 合入后叠）；
   **LINE 选了「新建」后追加一题**（Cowork、ERP 两个 LINE 入口），同一会话（同一批票）里同名只问一次。
3. 无人在场入口（文件夹 / 定时任务）不写。12-18 主会话按字面定：连账套记忆里人答过的 `Y` 也不用——Cowork 文件夹推送的
   `unattended=True` 经 `_decisions` → `decide` → `choices.resolve(unattended=True)`，这一项整个不判、载荷不带 `negallow`
   （自动推扫描只出提议、不推；ERP 没有无人在场的 Express 写账入口）。测试 `test_express_new_item_negallow` 守住。
4. 取消：第 1 节的 62 套多数值统计、Cowork 心跳报物料 `negallow`、第 5 节②乙、第 12 节问题 1–3 的选项（已定）。

**LINE 题的写法**（新增文案，官方简短；题名沿用 MR.ERP「อนุญาตให้สินค้าติดลบ」）：

| 位置 | 键 | 中文 | English | ไทย | 日本語 |
|---|---|---|---|---|---|
| 题名（品名下一行） | `express.item.negallow` | 允许负库存 | Allow negative stock | อนุญาตให้สินค้าติดลบ | マイナス在庫を許可 |
| 按钮 1 | `express.item.negallow.yes` | 是 | Yes | ใช่ | はい |
| 按钮 2 | `express.item.negallow.no` | 否 | No | ไม่ใช่ | いいえ |

消息形如「<对方 · 单号>（ERP）/ <品名> ↵ 允许负库存」+ 快捷按钮 [是] [否] [取消]。「否」= 不写、跟账套（账套不许负库存时等于不允许）。
网页 / CC 勾选框的标签同用 `express.item.negallow`。

**改动（提交 6eeaf3d27）**：

- `new_item_negallow.py` 收成定值：`value_for(answer)` 只有 `Y` 回 `Y`；去掉默认口径与 LINE 开关、账套多数。目录净化撤回物料 `negallow`
  （只留回执新建物料行的，写后读回用）。
- Cowork LINE（`line/items.py`）：「全部新建存货」后逐件问、「逐项选择」里选「新建存货」后当场问；答案经推送侧 `save_choices` 记进账套记忆
  （类 `negallow`，值 Y / N；`Cowork Express Choice.kind` 选项加 `negallow`）；会话里 `items_negallow` 记规范品名 → 答案，同名照记不再问。
- ERP LINE（`integrations/line_items.py`）：物料都定完、问仓之前多一步 `negallow`，逐件新建且动库存的行问；答案写进收单行选择（行上
  `negallow`）与 Express 物料记忆（同存货题归类键，答一次两份都写）；会话 `negallow_seen` 同名照记。
- 测试：`test_cowork_line_items`（新增一条）、`test_cowork_line_ask`（候选检查里跑：全部新建后多一题）、`test_erp_documents_manual`
  （新增一条；另把写在 `unittest.main()` 之后从没跑过的 `LineRecommendation` 挪到前面，现在会跑）。
- 产品地图：`erp.line.postback.erp_item` 被改到，合入 main 前要一条真机记录（拼车窗口安排）。

## 16. 各入口勾选界面（12-17，叠在提问重做 `pearnly/ask-redo-83c24d` = 8073ff003 之上）

主会话定：界面由本窗口接着做，叠在 ask-redo 上（它之后有调整再变基）；只加勾选框本身，不动出卡时机（`pearnly/cc-card-flow-8b8ce2` 在改）。

| 入口 | 做法 | 交回什么 | 服务端怎么记 |
|---|---|---|---|
| Cowork 网页提交弹窗（复核页红条同一个） | `targets.js`：存货题字段后跟原生 `Check`「允许负库存」，`depends_on` 存货题 = `__new__`，默认不勾 | 选了新建的存货：多一条 `{kind: negallow, subject: 同存货题, value: Y / N}` | `save_choices` 收 `negallow`（值只认 Y / N），记进账套记忆 |
| ERP 网页提交前 Express 弹窗 / 单据上的 Express 弹窗（含出入库、调整、调拨的物料题） | `transactions.js`：物料题（选项里有「新建」）后跟原生 `Check`，`depends_on` = `__new__` | 同上 | `precheck.save` / `api.answer`：`new_item_negallow.split_answers` 只认配上同一批「新建」的勾选，配不上整批拒 |
| CC 引导卡、代录开始卡（同一个提问卡 AskCard） | 选项可带 `check`：选「新建」后下面出 `components/ui` 勾选框（同「填数字」那种附加输入，选了不自动翻下一题） | 这一题答案带 `negallow: Y / N` | `guide.documents.check_answers` 只给存货题「新建」留这一键 → `contracts.expand` 展开成同归类键一项 → Cowork `precheck_source`（`CHOICE_KINDS` 加 `negallow`）/ ERP `precheck.save`；ERP 收单记录的「ERP 物料」题答「新建并入库」时写进收单行选择并记 Express 物料记忆（`operator.apply_intake_answers` → `line_items.remember_express_negallow`，LINE 同一个函数） |
| LINE（Cowork / ERP） | 见第 15 节；排版对齐提问重做：「对方 · 单号」/「允许负库存」/ 品名一行 | — | — |

公司页「记住的选择」：类别「允许负库存」、值「是 / 否」（Cowork `companies.choices.VALUE_LABELS`、ERP `cc_service._choice_rows`、CC `company-cards` 的类别表）。

文案：新增 `guide.negallow`（CC 前端四语）；网页与 LINE 用共用层 `express.item.negallow(.yes/.no)`。

截图：`~/pearnly-devtools/negallow-1217/shots/`（CC 组件展示页真组件；Cowork / ERP 本机实验栈 `pearnly-neg-*` 真页面，接口替身给题）。

## 12-19 真机 B6：非库存行不出「允许负库存」

- 现象（CC 1.12.43，代录开始卡，Cowork 销售服务行）：物料题选「新建」后卡上出「允许负库存」，勾上写成后读回新物料是非库存服务品（STKTYP 3）、
  NEGALLOW 空——勾了白勾。那一题是 7-11 缺口线的「销售服务行对不上出题」（`choices._sales_service_lines`），答「新建」= 新建非库存服务品
  （``item_choice = new``）；写入层本来只给定成库存行的新建行带 ``negallow``（`choices._new_item_negallow`），出题处没跟上。
- 改法：判据放在出题处、与写入同一份——这一题标 ``no_negallow``（`new_item_negallow.QUESTION_FLAG`；卡片层 `contracts.NO_NEGALLOW` 是同一个字，纯契约不导入写账规则，两边相等由测试守住）。
  其余存货题答「新建」都定成库存行，照旧出勾选。各入口读这个标记：CC 引导卡 / 代录开始卡 / 定时任务预选卡（两产品转卡片项时带上：
  Cowork `precheck_source.choice_items`、ERP `precheck._item`；CC `offersNegallow` 原本就认）、Cowork 网页提交 / 复核弹窗（`targets.js`）、
  ERP 网页单据弹窗（`transactions.js`）、Cowork LINE（选了新建不追问）。ERP 收单「新建并入库」本来就是库存行；ERP LINE 的 Express 题走共用
  `line_ask`，原本不问这一项。无人在场不用记住的 Y（``unattended``）不受影响。
- 测试：`tests/test_express_new_item_negallow.py` 两条——每一道存货题答「新建」并勾上，载荷带不带 ``negallow`` 恰好等于题上没标（销售 / 采购 ×
  三种过账类型 × 按行问与否，改前在销售服务行那几种组合上红）；各入口读这个标记的源码契约。`tests/test_cowork_line_items.py` 一条（LINE 不追问）。
  流程 `cowork.intake.submit-service-new`（网页弹窗选「新建」没有勾选框、没记答案）。
