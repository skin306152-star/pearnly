# 需求影响评估：LINE「选一个」提示句统一 + 超过 12 个才打字查找（12-18）

分支 `pearnly/line-pick-prompts-1218`（从 main 72e0c17e3 开）。清单与逐步证据：共享笔记「清单-LINE打字查找提示统一-1218.md」（按 72e0c17e3 只读，文件:行号都在那里）。

## 0. 需求原文与理解

- 用户 12-18 在 Cowork-test 真机看到部门那步「选择部门 / 输入部门名称的几个字查找」：「这样的文案是很愚蠢的……例如：选择公司 / 输入公司名称、税号或账套名查找，这种就挺好的啊。注意超过 12 个才让输入匹配」。用户看过清单后回「可以」（主会话转达，12-18）。
- A 句式：第一行「选择 X」；第二行「输入 <实际能搜的字段，顿号与「或」连接> 查找」，照 ERP 公司那句。列的字段必须是搜索代码真能搜到的。
- B 行为：候选 ≤12 直接列快捷按钮、不出第二行；>12 才出第二行请打字查找。
- 用户 / 主会话定的两点：ERP 选供应商 / 客户（固定 2 个 + 最近用过 10 个、对方更多才加那句）算符合，**只改文案**；DMS 订车问答每页 11 个 + 翻页**只改文案**。

## 1. 现有同类与复用

- 清单主表 23 步（Cowork 5、共用出题器 2、ERP 12、DMS 4）。「≤12 列按钮 / >12 两行打字 / 打字后列结果」这套写了约 9 遍，12 这个上限 5 处各定义一次（Core `line_ask.MAX_CHOICES`、Cw `flow.MAX_CHOICES`、Cw `items.MAX_RESULTS`、ERP `line_flow.MAX_CHOICES`、ERP `line_collection.MAX_CHOICES`）。
- 做法：在 Core `line_ui` 新加共用件 `pick.py`（纯函数，不导入 Frappe）：
  - `LIMIT = 12` 只定义这一处（理由写在定义处：LINE 快捷回复最多 13 个，留 1 个给「取消」）；
  - `prompt(first, second, options, fixed=())`：options ≤ LIMIT（**固定按钮不占名额**的口径见下）→ 第一行 + 全部按钮；> LIMIT → 两行 + 固定快捷项；
  - `results(...)`：打字后「找到 N 个」+ 前 12 个 + 请输入更多（现有词条）。
- **固定按钮占不占名额，在 `pick.py` 定义处写一次**：「取消」不占（它是第 13 个）；「上次使用 / 当前公司 / 推荐项 / 不记部门」这类快捷项**占**——它们和候选一起放在 12 个按钮里（现状如此：Cowork 部门「不记部门」、账套「上次使用」、ERP 公司「当前公司」都算进 12；不改现有阈值行为）。
- 三产品调同一份；第二行整句仍由各产品术语表各自声明（ADR-009），共用件只收已翻好的整句。

## 2. Frappe 原生能力

LINE 快捷回复不是 Desk 控件，无原生对应。搜索仍走各产品现有的服务端搜索（ERP `link_search` / `search_rules`、Cowork `account_search` / `precheck_source.search`），不新增一次取全。

## 3. 按类通用

- 文案：所有「选一个」步骤同一句式；改的是一类，不是部门一句。
- 行为不符合 B 的 5 处一起改：Cowork 选已有存货、ERP 选已有物料、ERP 收款选客户（≤12 改成直接列按钮，先取 13 条判多少）；Cowork 选仓（>12 补打字查找，按名称 / 编号）；共用出题器（13–20 个时也请打字查找；>20 时第 21 个以后选不到的缺陷修掉——改成候选内按名称 / 编码匹配，不截断）。
- 不改行为只改文案：ERP 选供应商 / 客户、DMS 订车问答翻页。

## 4. 上下游数据

只动 LINE 出题与匹配，不动落库字段、推送值。选中后的值与现在相同。

## 5. 隔离与权限

搜索仍按现有的公司 / 账套 / 权限范围；新增的「先取 13 条」走同一个搜索函数、同一权限过滤。

## 6. 入口

只 LINE（三产品）。网页、CC 不变。受影响入口（产品地图，`--files` 初查；实现后以 check-impact 为准）：
- Cowork：上传前账套 / 部门（`line/flow.py`）、识别后选已有存货 / 选仓（`line/items.py`）、识别后写账前置题（`cowork.line.postback.precheck`，真机行）。
- ERP：上传前公司 / 账套 / 对方、识别后选物料 / 仓（`erp.line.postback.erp_item`，真机行）、写账前置题（`erp.line.postback.precheck`，真机行）、LINE 收款公司 / 账套 / 菜单 / 日期 / 客户（`erp.line.collection`，流程）。
- DMS：订车问答车型 / 颜色（文案）。

## 7. 共用件与连带回归

- 新共用件 `line_ui/pick.py`（登记进 `scripts/impact/shared-parts.toml`，调用方逐个登记）；改到共用出题器 `write_precheck/line_ask.py`（已登记共用件）→ ERP、Cowork 识别后所有题。
- **与 LINE 不推送分支（`pearnly/line-no-push-triggered-1218`，86c7e44de）的交叠**：两边都改 Cowork `line/ask.py` 周边、ERP `line_questions.py` / `line_collection.py`、共用 `line_ui/`、Core / ERP / Cowork 的 `messages.tsv`。本分支不碰发送路径（reply / push / 待取箱），只改出题内容与匹配；预期冲突集中在三个 `messages.tsv` 文末与 `line_collection.py`。明天集成按「不推送在前、本分支在后」拣，我来解冲突（术语表冲突两边都保留，核对净行数）。
- **要重测的真机入口**（只能真机的行）：`cowork.line.postback.precheck`、`erp.line.postback.erp_item`、`erp.line.postback.precheck`——都已在不推送合并真机的 A 部分里；明天集成分支一遍验即可，**不增加真机行**，B 部分步骤里补「≤12 直接列按钮 / 13 个出两行」的看点（我把这几步加进合并步骤文件）。

## 8. 存储与成本

无新存储、无新外部调用。「先取 13 条」是一次带上限的服务端查询（`limit=13`），不取全。

## 9. 删除、作废、追溯

清掉孤儿词条：Cowork「存货科目组名称关键字查找」（代码已无人用）及其 translations 残留行；被替换的旧第二行词条随替换删除。

## 10. 文案与官方 UI

- 改已有文案：清单「建议四语」那张表全部 + 第一行「选择 X」统一（ERP「请选择供应商 / 客户 / 仓库 / 付款方式」去「请」、日文「を選んでください」→「を選択」）。用户 12-18 已同意（主会话转达），逐条登记 `scripts/i18n/copy-approved.tsv`，出处写本文件。
- 泰文 / 日文是照现有词条拼的草稿，未经母语核对——小表照实写。
- 交付附 `python3 scripts/check-copy.py --report` 与「改前 → 改后」全表。

## 11. 测试与验收

- 共用件单测：≤12 / =12 / =13 两边、固定按钮占名额、「取消」第 13 个、>20 不截断。
- 每个改行为的步骤补「12 个 / 13 个」两边用例：Cowork 存货、仓；ERP 物料、收款客户；共用出题器 13、21 个选项。
- 现有测试守住其余步骤行为不变（Cowork `test_cowork_line_intake` / `test_cowork_line_items` / `test_cowork_line_ask`、ERP `test_line_intake` / `test_erp_collection_line`、Core `test_write_precheck_line_ask`、DMS 运行时脚本）。
- 流程：`--changed`（含 `erp.line.collection`、`cowork.line.*`）。全程只用 reply，不新增 push（`test_line_no_push` 在不推送分支上守着；本分支不碰发送）。

## 12. 要问用户的点

无（两点已定）。

## 13. 工作量（机器耗时）

共用件 + 迁 9 处调用约 2 小时；5 处行为 + 用例约 1.5 小时；文案与登记约 1 小时；闸门 / 候选 / 流程 / code-review 机器约 1.5 小时。

## 14. 文案改前 → 改后（施工后 `check-copy.py --report` 摘录；改已有文案用户 12-18 已同意，主会话转达）

第一行统一「选择 X」、第二行只列这一步实际能搜的字段。Core 账套那句（`guide.line.search.accountSet`）只写「账套名称」：共用出题器候选内匹配只认选项的编码与名称，账套选项的名称不含税号，照实不写。

#### 1 改动已有文案（需用户先看）

| 来源·键 | 角色 | 中文 旧 → 新 | English | ไทย | 日本語 | 标记 | 登记 |
|---|---|---|---|---|---|---|---|
| pearnly_dms·dms.card.qa.TXT_ASK_CAR | LINE 卡片 | 车型 — 请输入车型简称进行搜索，例如 dmax → 车型 — 输入车型名称或代码查找 | Car model — type a short mode… → Car model — type the model name or code to find it | รุ่นรถ — กรุณาพิมพ์ชื่อรุ่นแบ… → รุ่นรถ — พิมพ์ชื่อหรือรหัสรุ่นรถเพื่อค้นหา | 車種 — 短い車種名を入力して検索（例：dmax） → 車種 — 車種名またはコードを入力して検索 |  | 未登记 |
| pearnly_dms·dms.card.qa.TXT_PAINT_MANY | LINE 卡片 | 还有更多颜色，可输入颜色名称搜索。 → 输入颜色名称或代码查找 | There are more colours. Type … → Type the colour name or code to find it | มีสีมากกว่านี้ พิมพ์ชื่อสีเพื… → พิมพ์ชื่อหรือรหัสสีเพื่อค้นหา | ほかにも色があります。色の名前を入力して検索できます。 → 色の名前またはコードを入力して検索 |  | 未登记 |
| pearnly_erp_portal·Choose the customer | 未知 | 请选择客户 → 选择客户 | Choose the customer | กรุณาเลือกลูกค้า → เลือกลูกค้า | 顧客を選んでください → 顧客を選択 | R-ALIGN | 未登记 |
| pearnly_erp_portal·Choose the payment method | 未知 | 请选择付款方式 → 选择付款方式 | Choose the payment method | กรุณาเลือกวิธีชำระเงิน → เลือกวิธีชำระเงิน | 支払方法を選んでください → 支払方法を選択 | R-ALIGN | 未登记 |
| pearnly_erp_portal·Choose the supplier | 未知 | 请选择供应商 → 选择供应商 | Choose the supplier | กรุณาเลือกผู้จำหน่าย → เลือกผู้จำหน่าย | 仕入先を選んでください → 仕入先を選択 | R-ALIGN | 未登记 |
| pearnly_erp_portal·Choose the warehouse | 未知 | 请选择仓库 → 选择仓库 | Choose the warehouse | กรุณาเลือกคลังสินค้า → เลือกคลังสินค้า | 倉庫を選んでください → 倉庫を選択 | R-ALIGN | 未登记 |
| pearnly_cowork·Type the company name, tax ID or account set to find it | 未知 | 输入公司名称或账套名称的关键字查找账套 → 输入公司名称、税号或账套名查找 | Type a few letters of the com… → Type the company name, tax ID or account set to find it | พิมพ์ชื่อบริษัทหรือชื่อชุดบัญ… → พิมพ์ชื่อบริษัท เลขประจำตัวผู้เสียภาษี หรือชุดบัญชีเพื่อค้นหา | 会社名または会計データ名の一部を入力して検索してください → 会社名・納税者番号・会計データ名を入力して検索 | R-DEV | 未登记 |
| pearnly_cowork·Type the department name or code to find it | 未知 | 输入部门名称的几个字查找 → 输入部门名称或编码查找 | Type a few letters of the dep… → Type the department name or code to find it | พิมพ์ชื่อแผนกบางส่วนเพื่อค้นหา → พิมพ์ชื่อหรือรหัสแผนกเพื่อค้นหา | 部門名の一部を入力して検索 → 部門名または部門コードを入力して検索 |  | 未登记 |
| pearnly_cowork·Type the item name or code to find it | 未知 | 请输入存货名称或编码 → 输入存货名称或编码查找 | Type the item name or code → Type the item name or code to find it | พิมพ์ชื่อหรือรหัสสินค้า → พิมพ์ชื่อหรือรหัสสินค้าเพื่อค้นหา | 品目名かコードを入力してください → 品目名またはコードを入力して検索 |  | 未登记 |
| pearnly_erp_portal·Type the account set name or folder name to find it | 未知 | 输入账套名称关键字查找 → 输入账套名称或文件夹名查找 | Type a word from the account … → Type the account set name or folder name to find it | พิมพ์คำในชื่อชุดบัญชีเพื่อค้น… → พิมพ์ชื่อชุดบัญชีหรือชื่อโฟลเดอร์เพื่อค้นหา | 会計データ名の一部を入力して検索 → 会計データ名またはフォルダ名を入力して検索 |  | 未登记 |
| pearnly_erp_portal·Type the customer name, code, tax ID or phone to find it | 未知 | 输入客户名称关键字查找 → 输入客户名称、编号、税号或电话查找 | Type a word from the customer… → Type the customer name, code, tax ID or phone to find it | พิมพ์คำในชื่อลูกค้าเพื่อค้นหา → พิมพ์ชื่อลูกค้า รหัส เลขประจำตัวผู้เสียภาษี หรือเบอร์โทรเพื่อค้นหา | 顧客名の一部を入力して検索 → 顧客名・コード・納税者番号・電話番号を入力して検索 | R-DEV | 未登记 |
| pearnly_erp_portal·Type the menu name or code to find it | 未知 | 输入菜单名称关键字查找 → 输入菜单名称或代码查找 | Type a word from the menu nam… → Type the menu name or code to find it | พิมพ์คำในชื่อเมนูเพื่อค้นหา → พิมพ์ชื่อหรือรหัสเมนูเพื่อค้นหา | メニュー名の一部を入力して検索 → メニュー名またはコードを入力して検索 |  | 未登记 |
| pearnly_erp_portal·Type the supplier name, code, tax ID or phone to find it | 未知 | 输入供应商名称关键字查找 → 输入供应商名称、编号、税号或电话查找 | Type a word from the supplier… → Type the supplier name, code, tax ID or phone to find it | พิมพ์คำในชื่อผู้จำหน่ายเพื่อค… → พิมพ์ชื่อผู้จำหน่าย รหัส เลขประจำตัวผู้เสียภาษี หรือเบอร์โทรเพื่อค้นหา | 仕入先名の一部を入力して検索 → 仕入先名・コード・納税者番号・電話番号を入力して検索 | R-DEV | 未登记 |
| pearnly_erp_portal·Type the warehouse name or code to find it | 未知 | 输入仓库名称关键字查找 → 输入仓库名称或编号查找 | Type a word from the warehous… → Type the warehouse name or code to find it | พิมพ์คำในชื่อคลังสินค้าเพื่อค… → พิมพ์ชื่อหรือรหัสคลังสินค้าเพื่อค้นหา | 倉庫名の一部を入力して検索 → 倉庫名またはコードを入力して検索 |  | 未登记 |

#### 2 新增文案

| 来源·键 | 角色 | 中文 | English | ไทย | 日本語 | 字数 | 标记 |
|---|---|---|---|---|---|---|---|
| pearnly_core·guide.line.choose | 未知 | 选择{label} | Choose {label} | เลือก{label} | {label}を選択 | 4 |  |
| pearnly_core·guide.line.search.account | 未知 | 输入科目名称或编号查找 | Type the account name or code to find it | พิมพ์ชื่อหรือรหัสบัญชีเพื่อค้นหา | 勘定科目名または勘定科目コードを入力して検索 | 11 |  |
| pearnly_core·guide.line.search.accountSet | 未知 | 输入账套名称查找 | Type the account set name to find it | พิมพ์ชื่อชุดบัญชีเพื่อค้นหา | 会計データ名を入力して検索 | 8 |  |
| pearnly_core·guide.line.search.item | 未知 | 输入物料名称或编码查找 | Type the product name or code to find it | พิมพ์ชื่อหรือรหัสสินค้าเพื่อค้นหา | 商品名またはコードを入力して検索 | 11 |  |
| pearnly_core·guide.line.search.location | 未知 | 输入仓库名称或编号查找 | Type the warehouse name or code to find it | พิมพ์ชื่อหรือรหัสคลังสินค้าเพื่อค้นหา | 倉庫名またはコードを入力して検索 | 11 |  |
| pearnly_core·guide.line.search.mrerpMenu | 未知 | 输入菜单名称或代码查找 | Type the menu name or code to find it | พิมพ์ชื่อหรือรหัสเมนูเพื่อค้นหา | メニュー名またはコードを入力して検索 | 11 |  |
| pearnly_core·guide.line.search.party | 未知 | 输入名称、编号或税号查找 | Type the name, code or tax ID to find it | พิมพ์ชื่อ รหัส หรือเลขประจำตัวผู้เสียภาษีเพื่อค้นหา | 名前・コード・納税者番号を入力して検索 | 12 | R-DEV |
| pearnly_core·guide.line.search.stockGroup | 未知 | 输入存货科目组名称或科目编号查找 | Type the inventory account group name or account code to fi… | พิมพ์ชื่อกลุ่มบัญชีสินค้าคงเหลือหรือรหัสบัญชีเพื่อค้นหา | 在庫勘定グループ名または勘定科目コードを入力して検索 | 16 |  |
| pearnly_cowork·Choose the account set | 未知 | 选择账套 | Choose the account set | เลือกชุดบัญชี | 会計データを選択 | 4 |  |
| pearnly_cowork·Choose the item | 未知 | 选择存货 | Choose the item | เลือกสินค้า | 品目を選択 | 4 |  |
| pearnly_cowork·Choose the warehouse | 未知 | 选择仓库 | Choose the warehouse | เลือกคลังสินค้า | 倉庫を選択 | 4 |  |
| pearnly_cowork·Found {0} warehouses. Tap the number to choose: | 未知 | 找到 {0} 个仓库，请点击序号选择： | Found {0} warehouses. Tap the number to choose: | พบ {0} คลังสินค้า กรุณาแตะหมายเลขเพื่อเลือก: | {0} 件の倉庫が見つかりました。番号をタップして選択してください： | 16 | R-SENT |
| pearnly_cowork·Type the warehouse name or code to find it | 未知 | 输入仓库名称或编号查找 | Type the warehouse name or code to find it | พิมพ์ชื่อหรือรหัสคลังสินค้าเพื่อค้นหา | 倉庫名またはコードを入力して検索 | 11 |  |
| pearnly_erp_portal·Choose the collection date | 未知 | 选择收款日期 | Choose the collection date | เลือกวันที่รับเงิน | 入金日を選択 | 6 |  |
| pearnly_erp_portal·Choose the item | 未知 | 选择物料 | Choose the item | เลือกสินค้า | 品目を選択 | 4 |  |
| pearnly_erp_portal·Type the customer name, code, tax ID, phone or document numb… | 未知 | 输入客户名称、编号、税号、电话或单号查找 | Type the customer name, code, tax ID, phone or document num… | พิมพ์ชื่อลูกค้า รหัส เลขประจำตัวผู้เสียภาษี เบอร์โทร หรือเล… | 顧客名・コード・納税者番号・電話番号・伝票番号を入力して検索 | 20 | R-DEV R-LEN↑ |
| pearnly_erp_portal·Type the date, e.g. 31/12/2569 | 未知 | 输入日期，例如 31/12/2569 | Type the date, e.g. 31/12/2569 | พิมพ์วันที่ เช่น 31/12/2569 | 日付を入力（例：31/12/2569） | 15 | R-EG R-PAREN |
| pearnly_erp_portal·Type the item name, code or barcode to find it | 未知 | 输入物料名称、编码或条码查找 | Type the item name, code or barcode to find it | พิมพ์ชื่อสินค้า รหัส หรือบาร์โค้ดเพื่อค้นหา | 品目名・コード・バーコードを入力して検索 | 14 |  |

#### 3 删除文案

| 来源·键 | 原中文 |
|---|---|
| pearnly_cowork·Choose the company | 选择公司 |
| pearnly_cowork·Type a word from the inventory account group name to find it | 输入存货科目组名称关键字查找 |
| pearnly_erp_portal·Type the customer code or part of the name | 输入客户编号或名称 |
| pearnly_erp_portal·Type the date | 输入日期 |
| pearnly_erp_portal·erp.line.items.type | 请输入物料名称或编码 |

#### 4 译文改动（中文未变）

| 来源·键 | 语言 | 旧 → 新 |
|---|---|---|
| pearnly_erp_portal·Choose the company | ja | 会社を選んでください → 会社を選択 |
