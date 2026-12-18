# 需求影响评估：ERP LINE 选完公司就问同期多本写进哪本（12-18 第四项）

> 用户 12-18 真机（ERP-TEST，มานะชัย 三本同年度账套 69MANACC / 69MANAC7 / 69MANAC5）：识别后才问账套；原话「账套不是在第一步的时候就选了吗」。
> 用户定：选完公司，同一时期挂了不止一本的紧跟着问；一本的不问；跨年度（68 一本、69 一本）不算多本。

## 0. 现状与定因

- ERP LINE 上传前选的是 **ERP 公司**（`integrations/line_flow.py`：入口 → 公司 → 对方 → 已付 → 付款方式 → 上传）。写进哪本到识别后才按「税号 + 分店 + 单据日期」现挑（`express/target.pick`）；同期两本以上、这家这个会计年度还没选过 → `SEVERAL_BOOKS` 停下，LINE 出卡前那道 `account_set` 题（`express/precheck.py:709`，共用出题器）。答了按「公司 × 会计年度」记住（`choices.ACCOUNT_SET`，subject = `year:<本年期间起始日>`），以后同年度不再问。
- 同一产品的 **LINE 收款已经这么做**：选公司后 `collection.service.book_options(company, day)` → 有同期多本就问 `_ask_book`（「Choose the account set」+ 编号全名 + 短名按钮）→ `choose_book` 记进同一份 `choices.ACCOUNT_SET`（`integrations/line_collection.py:428-495`）。

## 1. 「同一时期不止一本」怎么判（票面日期未知）

- 建议按**今天**判，复用现成的 `account_match.for_day`（本年期间覆盖今天的；没有就用含今天的次年段）：返回两本以上且这家这个会计年度没选过 → 问；一本 / 没有 → 不问。
- 跨年度两本（68、69）：今天只落在 69 的本年期间里 → 一本 → 不问。
- 期间没报全的账套：`fiscal_part` 认不出期间的不算「覆盖今天」，`for_day` 在同组有期间没报全时回空（`_newer_unknown`）→ 不问，照旧留到识别后按票面日期判。不猜。
- 不用「两两期间重叠」另写一套：同组账套「本年期间覆盖同一天」就是重叠，且与识别后挑账套是同一个函数，两边口径不会分叉。
- 「没有账套覆盖今天、期间最晚的几本并列」（`masters_choice` 里的那种）上传前不问：没有当期账套时票大多是往年的，按票面日期识别后再定。

## 2. 选的那本怎么成为定值传到识别后

- 选中即 `choices.remember(公司, ACCOUNT_SET, year:<起始日>, 账套键)`——与识别后那道题、网页单据、LINE 收款、CC 默认账套**同一份记忆**。识别后 `target.pick` 对落在这个会计年度的票读到它 → 直接用，不再问。不在 LINE 会话里另存一份。
- 票面日期不在所选那本的会计年度（选了 69 的，票是 68 的）：**建议回到按日期自动定**——那张票按 68 年度现挑（68 只有一本就直接用；68 也有多本且没选过才问一次）。理由：① 记忆本来就按会计年度分，69 选的那本对 68 的票不适用；② 若改成「期间不符」拒写，往年补录的票在 LINE 上就写不进去，且用户这时没有办法改（上传前问的是 69 年度）；③ 网页、CC 对话外的 ERP 入口现在都是这样。**此点请主会话定。**
- 已经选过（记忆里有）的公司：上传前**不再问**（与识别后、网页、收款一致：「按公司按年度问一次」，用户 10-17）。若要「每批都问」，那是改记忆口径，需另定。

## 3. 各入口同类核对（只列现状，本项只改 LINE 采购 / 销售上传识别）

| 入口 | 现状 | 本项 |
| --- | --- | --- |
| LINE 采购 / 销售 · 上传识别 | 识别后才问 | **改：选完公司就问**（采购、销售同一个 `line_flow`，一起覆盖） |
| LINE 采购 / 销售 · 手动录入 | 打开网页空白新建页，在网页上按日期挑 / 停下问 | 不改（走网页） |
| LINE 收款 | 已在选公司后问（`_ask_book`）；真机 A 窗口今天在改问日期与出卡顺序 | **不动该文件**，只调用 / 复用 |
| ERP 网页单据 | 单据上按日期挑；同期多本没选过 → 单据上「选一次」 | 不改 |
| ERP CC 引导 / 直写 / 代录 | 对话账套（公司选择时定）为准 | 不改 |
| ERP LINE MR.ERP 账本 | `mrerp_catalog.pick` 同一份记忆；识别后同样可能问 | 建议一起覆盖（收款的 `book_options` 已按 `ledger.handles` 分 Express / MR.ERP） |

## 4. 复用与改动点

- **问法与文案**：照 LINE 收款 `_ask_book` 那一套（「Choose the account set」、编号全名、短名按钮、取消）。没有新文案。选项多于 12：收款那步截前 12（`[:MAX_CHOICES]`），没有打字查找；采购这里沿用 `line_flow` 现成的打字查找（`SEARCHED` 步骤），不新造文案——要给这一步配查找提示，就复用公司步「Type the company name, tax ID or account set to find it」，或与主会话定截前 12。
- **判断与记忆**：`collection.service.book_options / choose_book` 里核心是 `target.pick` / `mrerp_catalog.pick` + `choices.remember` + `_with_short`，但带收款权限闸（`guard.require(collection.write)`），采购员未必有。建议：把「今天这家同期几本没选过 → 选项（带短名）」与「选一本记住」提成 `express` 域的公开函数（不带权限闸），收款与 LINE 采购销售各自先核自己的权限再调。**这要动 `collection/service.py`（只把两段搬出去、改成调用新函数，行为不变）——与真机 A 窗口改的收款文件有交叠，请主会话先协调**；不想碰的话，LINE 采购销售这边另写一份薄调用（`target.pick(row, today)` + `_with_short` 同逻辑），代价是有两份。
- `line_flow._pending`：公司之后加一步 `book`（只在上述条件成立时出现），答案经 `answer()` 只认当前一步、只认列出的选项；权限按 `direction.write` 服务端判。
- 全部 reply（webhook 里那次回复），不 push。账套名照 Express 原名（名称 · 位置），不改。

## 5. 隔离、上下游、成本、删除

- 记忆按 ERP 公司存，选项只来自这家（税号 + 分店）CC 报的账套，不串公司。
- Express / CC 载荷不变（写入仍按 `target.pick` 定的那本）。
- 无新增外部调用、无新增存储（复用 `choices` 一行）。不涉及删除。

## 6. 测试

- 离线（`test_line_intake` 同套替身）：一本的公司不多问一步；同期两本上传前问、选后识别出卡前不再出 `account_set` 题；跨年两本不问；期间没报全不问（留到识别后）；已选过不问；旧按钮 / 非列出值不认；无 `direction.write` 不能记。
- 实验栈流程：`erp.line.*` 受影响项照跑。只用测试账套造「同公司同期两本」，**不碰 มานะชัย 三本真实客户账套**。
- 真机（三星，排队）：测试公司同期两本 → 选公司后即问。

## 7. 工作量

- 写码 + 离线测试约 2–3 小时，闸门 / 候选 / 流程约 1.5 小时（机器）。另开分支，不与第一、二条同车。

## 待主会话定

| # | 问题 | 我的建议 |
| --- | --- | --- |
| 1 | 票面日期不在所选会计年度 | 回到按日期自动定（理由见 2） |
| 2 | 已选过的公司上传前还问不问 | 不问（同一份「按公司按年度问一次」记忆） |
| 3 | 抽公共函数要动 `collection/service.py`（与 A 窗口交叠） | 先问 A 窗口；冲突就先写薄调用、之后再收 |
| 4 | MR.ERP 账本的公司一起覆盖 | 一起（同一份记忆、收款已覆盖） |
| 5 | 选项多于 12 | 沿用 `line_flow` 打字查找；或同收款截前 12 |

## 审定（主会话 12-18）与施工记录

- (a) 票面日期不在所选会计年度 → **按日期自动定**（那一年只有一本直接写；也有多本且没选过才问一次）。测试 `test_a_document_of_another_year_is_picked_by_its_own_date`。
- (b) 已选过的公司上传前不再问，沿用「公司 × 会计年度问一次并记住」。**记住后想换一本的路（现状，12-18 更正）**：CC 的公司页（`/assistant`，网页与 CC 桌面版同一页）→「记住的选择」卡删那一条（后端 `masters/cc_service.detail → _choice_rows`、删 `masters/cc_companies.choice_forget`，要写权限；账套这类记忆显示为「当前账套」、对象是会计年度、值是账套名）；**不在 ERP Desk 公司页**（原写法有误）。删后下次在 LINE 选完公司会重新问；LINE 上没有改的路（不新加入口）。
- (c) 核心逻辑只留一份：本分支先建 `express/book_choice.py`（`question` / `choose` / `with_short`，不带权限闸），LINE 采购 / 销售调它；**收款的 `book_options` / `choose_book` / `_with_short` 改成调它、收款「只截前 12」改成同一套打字查找，等「收款日期已进 main」后变基再做**（行为不变，用收款现有测试守住）。在那之前 `_with_short` 暂有两份。
- (d) 超过 12 本：`line_flow` 打字查找（新增词条「Type a word from the account set name to find it」四语），不截断。测试 `test_more_than_twelve_books_are_found_by_typing_not_cut`。
- 判据用 `target.pick` / `mrerp.catalog.pick`（内部 `account_match.for_day`），不用 `target.masters_choice`：两者同一条 `for_day` 链，但 `masters_choice` 在「没有账套覆盖今天」时还会拿期间最晚并列的几本来问（主档同步用），上传前不该为往年票提前问。
- 选公司时打的是账套目录名 / 账套键、且正是这家同期几本之一 → 直接当选定记住、不再问（`_named_book`）。测试 `test_typing_a_book_name_at_the_company_step_chooses_that_book`。
- MR.ERP 账本同一份记忆一起覆盖（`book_choice.picked` 按 `mrerp.push.handles` 分派）。MR.ERP 一家一个年度一般一本，同期两本只在同一家在两条连接 / 两个公司代码各开了一份时出现。测试 `test_mrerp_books_use_the_same_memory`。
- 同类核对补充：ERP 库存单（`express/stock_entry.py:322`）同期多本也停在同一原因，但库存单不经 LINE 上传前流程（LINE「盘点」打开网页 / LIFF），在网页单据上问——不在这一处覆盖。

## 真机跟进（12-18，分支 pearnly/erp-line-book-first-fix-1218）

- ① 选公司时打的账套名对上多家公司、再选其中一家：这家以该词为名的账套唯一 → 直接选定记住，不唯一照旧问（`line_flow` 记下打的字，按钮与打序号两条路都认）。
- ② 账套按钮只放序号（采购 / 销售 book 步、收款 `_ask_book` 与两处打字找结果），问句保留编号全名，同 Cowork 账套步。
- ③ 上传前那几步（`handlers` 里 `line_flow` 的 start / answer / search / not_ready / ask_again）整体以绑定用户执行（`_as`），记住的选择 `chosen_by` 是绑定用户（原为 Guest）；逐步核过没有哪一步靠 Guest 才通过。
- ④ 「记住的选择」卡的位置更正如上。
