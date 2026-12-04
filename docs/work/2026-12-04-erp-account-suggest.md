# ERP 进项费用科目给推荐（对齐 Cowork）· 12-04

## 现象与根因
拼车第 6 任测 8b 时，ERP 代录写入计划前的题卡问 PE2569-000065 的「科目」只出「其他」。所有出题卡（引导卡、开始前卡、LINE 出题）都走同一处出题与推荐项显示（`assistant.guide.documents._show_recommended`、`write_precheck.line_ask`），渲染没漏；
ERP 服务端 `express.precheck._preselect` 对进项费用科目（kind account）没有预选规则，只认记住过的，没记住就空。Cowork 同一题用 `account_suggest` 给建议。

## 改法
- `account_suggest`（纯计算、无依赖）从 Cowork `push/express` 移到共用层 `pearnly_core/write_precheck/account_suggest.py`，Cowork 改从共用层导入，行为逐字不变（`tests/test_cowork_account_suggest.py` 原样通过）。
- ERP `_preselect`：进项 account 用它按这份账套科目表 + 票面品名 / 卖方名给建议，第一个作推荐（来源 suggested、依据「科目名称对得上」，沿用已有词条）。ERP 没有供应商 Express 科目历史，只按名称与大类，不新增读账本。销项收入科目不变。（第二批起：历史改用 ERP 自己写成的单、收入科目也预选，见下文第二节）
- 显示：卡上标推荐、不预先勾选（同引导卡）。
- 与 Cowork 的差异（本节当时不改 Cowork）：Cowork 网页复核 / 待处理页（`public/desk/targets.js`）把第一个建议设成默认值。第二批已统一，见第二节。

## 共用件连带回归（`python3 scripts/check-impact.py`：write-precheck 10 个入口）

| 入口 | 结果 |
|---|---|
| cowork.express.push、cowork.cc-chat.push、cowork.companies、cowork.page.intake、cowork.mrerp.push、cowork.line.precheck-questions | Cowork 只换导入路径，建议结果由原单测锁住；真机见下 |
| erp.cc.write、erp.line.precheck-questions、cc.operator.page、cc.operator.thread | 真机见下 |
| erp.cc.pos-day、erp.cc.companies | 没测到：收银日汇总、公司页不出进项费用科目题 |

## 真机

## 二、两产品预选统一成一个分派（12-04 主会话审定，第二批）

基线 `28b17ca84`（上一节）。依据：同类核对表（主会话侧笔记 `ERP-Cowork-题型推荐-同类核对表-1204.md`，29 行）。

### 改法

- **唯一分派**：共用层 `write_precheck/preselect.py` 新增 `propose(item, **data) -> (值, 来源, 依据词条)`（纯函数，不连库）。题目是共用写账规则
  `choices.resolve` 出的 `{kind, subject, label, current, options, history}`，产品把自己的数据按同一组关键字交进来（科目表 `accounts`、
  费用科目建议 `suggested`、票面 `fields` / `direction`、对方分店 `branch`、次数 `counts` / 合格组 `allowed`、可写账套 `writable`、登记户
  `tax_id` / `taxed_sales`、记账画像 `unreported`）。分派认的 15 类见 `preselect.KINDS`。
- **薄适配**：ERP `express.precheck._preselect` 只按 ERP 取法组数据再调 `propose`；Cowork 一处适配 `push/express/decide.proposal`，判定卡
  （`assistant.precheck_source._preselect`）、复核页默认值（`service._choices` 给每题带的 `preselect`）、存货科目组推荐（`_choices` 的
  `stock_group.recommended`）都经它；录不录、入账方式两题也经 `propose`。`stock_acc_group.most_used_group` 删除（只留一份）。
- **依据词条**：11 条 `express.precheck.note.*` 从 ERP 术语表原样移到共用层术语表（四语一字未改）；科目建议的依据按建议来源取词条
  （名称 / 会计说的类别 →「科目名称对得上」，历史 →「按 Express 历史单据」`guide.why.history`），默认收入科目用「账套设置」
  `guide.why.book_setting`。Cowork 卡上不再放 `account_suggest` 的英文原句（`reason` 仍留在建议里给模型）。没有新增文案。
- **本批补齐**（核对表 #4 #7 #8 #11 #12）：
  - #4 销项收入科目：两边预选账套默认收入科目（`current` 在科目表里，来源规则）；Cowork `_suggest` 不再给收入题挂费用科目建议，
    `_settled_account` 只看进项那题。
  - #7 存货科目组：两边同一函数（`preselect.most_used`）、同一来源（按使用次数 HISTORY）；平手取编码小的，都没挂过不推荐（Cowork 原来取
    列表第一个、来源规则）。
  - #8 默认仓：**已一致（两边都不推荐，用户 12-04 原话「都不推荐默认仓」）**：多仓不预选、不推荐，只有一个仓时就是它；见文末。
  - #11 / #12 服务口径：共用写账规则出题时把本账套口径串并集带在题上（`history`：进项取供应商档、销项取客户档），两边按它预选；修正 ERP
    销项拿了供应商口径。ERP 电脑拦下后补问的那一题没带历史，按归类键方向用同一函数 `preselect.service_vat_history` 取。
- **① ERP 进项费用科目历史**：`express.precheck._account_history` 读 ERP 自己存的写账件载荷——这家供应商（13 位税号，没有按名称）近 12 个月
  写成的采购单（单据 `written`、写账件 `success`）记的 `items_account`，按次数排成 `[{code, docs, last}]` 交 `account_suggest`；账套默认兜底
  （`config_default`）、按行自带（`item`）的不算。最多看最近 100 张，不请电脑读账本。ERP 单据与行上本身没有存科目的字段，只有写账件载荷里有。
  仍没有 Cowork 的「≥3 张同科目直接已定」（那是 Cowork 的 Express 历史读回 + 公司规则，有意不同 #3）。
- **⑥ hint**：共用层 `products.check` 只给声明了 `hint` 参数的产品传会计在 CC 对话里说的费用类别；ERP `precheck.check(company, doc_ids,
  hint=None)` 接上，判定期间经 `frappe.local` 交给科目建议。网页提交前弹窗、单据页、代录预检、LINE 不经 `check`，拿不到、不传。
- **③ 网页入口统一到判定卡预选**：ERP 单据页（转人工后）「选一次」经 `precheck.recommended` 取同一份预选作默认值、推荐项排第一；Cowork 复核页
  `targets.js` 没有当前值的题用服务端每题给的 `preselect` 作默认值（写账规则的 `current` 仍优先；费用科目仍是第一条建议，见文末修复）。
- **④ ERP「已定」区对齐 Cowork**：ERP 写账准备记下 `resolve(trace=…)` 用了哪个记住的归类键，卡上把记住的费用科目、小票税额列进「已定」
  （来源 remembered，只认库里真记着、与这次用的值相同的），改了照记；现 / 赊不列（ERP 单据自带 paid / unpaid）。

### ② 四个「不点也照预选写」的出口

| 出口 | 改前（确认前卡上） | 本批 |
|---|---|---|
| 写入计划卡（`assistant/write_plan.make` + `tool-uis/write-plan.tsx`） | 只有公司、账套、张数、跳过清单；预选一项都不列 | 计划回 `proposed`（照写单里预选、没人点的项：题目、预选值、依据，按本轮语言，同引导卡翻法 `guide.documents.proposals`），计划卡在步骤行下单独列出（标题沿用「推荐」，同跳过清单版式）；给模型的说明要求逐项复述 |
| 代录 `agreed_answers`（`write_plan.start` → `hand_in`） | 开始卡上推荐项有值与名称、没有依据；计划卡不列 | 同意的就是上面那张计划卡：照交的预选逐项连依据列出 |
| LINE「ยืนยัน」 | 代码里没有一键照预选确认：LINE 逐题问，记答 `guided=True`，没点的预选不生效（ERP `integrations/intake` 也按未定）；ERP 收款的 ยืนยัน 与写账前置判定无关 | 不是「照预选写」的出口，不改；逐题按钮推荐项排第一、带名称，没有依据（如要加：`line_ask._render` 正文加一行，未做） |
| 网页待处理（共用卡 `pending.tsx` → `write_precheck.api.answer`，`guided=False` 旧口径） | 推荐项有值、名称、「推荐」，没有依据 | 判定卡每个预选项带 `why`（选项 note，否则 `guide.why.<类>.<来源>` → `guide.why.<来源>`），通用提问卡把它放在推荐项下面的说明行 |

Cowork 复核页 `targets.js` 要点「保存」才交，不是照预选写的出口；默认值已统一（③）。

### 同类核对栏（照核对表逐行）

| # | 题型 | 结论 |
|---|---|---|
| 1 | party 对方档 | 已一致（改经 `propose`；依据词条 Cowork 也带上） |
| 2 | item 存货对照 | 已一致（经 `propose`） |
| 3 | account 进项费用科目 | 本批补（已做）：同一分派、同一依据词条、ERP 接历史（自己的写账件）与 hint；有意不同：Cowork 的「Express 历史 ≥3 张直接已定」与公司规则 ERP 没有 |
| 4 | account 销项收入科目 | 本批补（已做） |
| 5 | account 出入库单科目 | 有意不同（Cowork 没有出入库单；ERP 不预选） |
| 6 | stock_book 领用簿 | 有意不同（同上） |
| 7 | stock_group 存货科目组 | 本批补（已做） |
| 8 | location 默认仓 | 已一致（两边都不推荐，用户 12-04 原话「都不推荐默认仓」）：多仓不预选不推荐，单仓照旧；不出题时写入照主仓的兜底不变 |
| 9 | payment 现 / 赊 | 有意不同（ERP 单据自带；Cowork 经 `propose`） |
| 10 | vat 小票税额 | 已一致（经 `propose`）；ERP 已定区本批也列（④） |
| 11 | service_vat 进项 | 本批补（已做） |
| 12 | service_vat 销项 | 本批补（已做） |
| 13 | receipt 收款科目 | 已一致（经 `propose`） |
| 14 | refund 退货科目 | 有意不同（只 ERP，经 `propose`） |
| 15 | vat_registered | 有意不同（只 ERP，经 `propose`） |
| 16 | exempt_mode | 有意不同（只 ERP，经 `propose`） |
| 17 | department | 已一致（两边不出题） |
| 18 | detail 明细对不上 | 已一致（不预选） |
| 19 | account_set | 有意不同（ERP 经 `propose`；Cowork LINE 票是「做不做」类不预选） |
| 20 | current_book | 有意不同（只 Cowork，记住的） |
| 21 | direction | 有意不同（只 Cowork，不预选） |
| 22 | document_policy | 有意不同（只 Cowork，经 `propose`） |
| 23 | goods_posting | 有意不同（只 Cowork，经 `propose`） |
| 24 | operator_form | 已一致（记住的） |
| 25 | operator_dialog | 已一致（记住的） |
| 26 | mrerp_menu | 已一致（不预选） |
| 27 | mrerp_default | 已一致（不预选） |
| 28 | unit / negative_stock / cost_basis / cash_account | 已一致（两边都未接） |
| 29 | new_party / new_item / posting_kind | 已一致（两边都未接） |

网页入口：ERP 单据页「选一次」、Cowork 复核页本批统一到判定卡预选（③）。

### 守护

- `tests/test_preselect_parity.py`（工作流已登记）：同一张票、同一份账套资料、同一道题，ERP `_preselect` 与 Cowork `decide.proposal` 的
  `(值, 来源, 依据)` 相同（party / item / account 进项、带 hint、带历史、收入科目 / vat / service_vat 进销项 / receipt / location /
  stock_group）；只一边有的类列白名单（ERP：account_set、refund、vat_registered、exempt_mode、出入库单科目；Cowork：payment、
  document_policy、goods_posting），分派认的每一类不是对拍过就在白名单里；四个产品文件里不得直接调单项预选规则或 `most_used_group`。
- 其余：`test_erp_write_precheck`（ERP 已定项、历史替身）、`test_cowork_write_precheck`（依据词条、存货科目组来源改为按次数）、
  `test_cowork_express_preflight`（推荐改由分派给）、`test_write_plan`（计划带 `proposed`）、`test_cc_guide_documents`（`proposals` 与
  卡上 `why`）、`test_write_precheck`（边界清单补 `re`，上一提交起的存量失败）。复核页契约样本 `tests/fixtures/cc-pending-contract.json`
  的科目题多了 `preselect`（建议本身不变）。

### 共用件连带回归（`check-impact.py`：express-rules 21 个、write-precheck 10 个入口）

离线单测全过（见提交）；真机全部没测到，进集成分支由拼车窗口安排。产品地图命中只能真机的一行，待补：

真机记录 | cowork.line.postback.precheck | 2026-12-04 | a0bdd22f4 | 未上真机 | 没测到：本窗口不碰测试站，待拼车窗口安排真机后补这一行 |

另需真机看的（不在产品地图只能真机行里）：ERP / Cowork 写入计划卡的「推荐」清单、待处理卡推荐项下的依据、ERP 单据页「选一次」默认值、
Cowork 复核页默认值、ERP 卡上「已定」项改值。

### 本机全闸门 4 项红的修复（基于 891a32a67）

- **循环里查库**（`check-loop-queries`，precheck.py 21→22）：新增的是单据页「选一次」`recommended` 逐项调 `_preselect`。改法：
  - 科目历史在库里按科目聚合（只取载荷里 `items_account` / `account_source` 两个键，`JSON_VALUE` + `GROUP BY`，最多 20 个科目），不再把整份
    载荷取回逐条解析（code-review 第 3 条）；
  - 一次判定（`check` / 单据页 `recommended`）里同一家供应商只查一次（`_memo`，只在这次判定里有效，判定外不留缓存）；
  - 「已定」项核对库里记着的值改成一批一次取回（`_check` 循环外 `choices.remembered`，经 `document_view(..., stored=)` 交下去），不再逐张查；
  - `recommended` 的循环是一张单停下要人选的那几项，有界，那一行标 `loop-query`。现在 883 处，未超基线。
- **push 纯规则**（`test_cowork_push_purity`）：`decide.py` 只导入 `pearnly_core.write_precheck.preselect`（纯函数，Boundary 测试核对不导入
  Frappe），白名单只加这一个模块并写明依据；同包的 api / products 是接口层，不放。
- **复核页默认值**（`node --test tests/test-push-choice-suggest.cjs`）：这条测试的场景是**进项费用科目题**，不属于核对表的有意修正，
  原来第一条建议就该是默认值——是统一时带坏的。已修代码、不改原测试：默认值顺序恢复为「写账规则给的当前值 → 服务端预选 → 第一条建议」
  （服务端进项费用科目的预选本来就是第一条建议，旧回包没有 `preselect` 时照旧兜底）。**Cowork 复核页行为变化只有**：当前值为空的题
  （对方档、收入科目、默认仓等）现在有默认值，取判定卡同一份预选；费用科目题默认仍是第一条建议，有当前值的照旧用当前值。新增一条前端
  测试锁住这三种情况。
- 产品地图 `cowork.line.postback.precheck` 的「没测到」留着，等真机补。

### 产品自己出的开始前卡片项（12-04 第三批，真机：运输费票「ค่าขนส่งสินค้า」）

卡片项不只来自写账前置判定（共用写账规则 `choices.resolve` 出的题），还有产品自己出的。逐个核：

| 产品 | 入口 | 题 | 结论 |
|---|---|---|---|
| ERP | `express.operator.intake_items`（收单记录，CC 代录 / 直写开始前卡、LINE 出卡前） | 付款 | 本批补（已做）：经 `propose`（`operator.payment_proposal`）；有意不同：不交票种（ERP 采购单 = 已付 + 到货，10-28） |
| ERP | 同上 | 「ERP 物料」行 | 本批补（已做）：「新建并入库」「只记账」成为固定可点选项（同 LINE 按钮），「选已有」照旧搜索；推荐经 `propose`（与 Cowork 存货对照题同一分派） |
| ERP | 同上 | 仓库 | 已一致：只有一个仓时预选，多仓不推荐（同 #8，用户 12-04） |
| ERP | 同上 | 小票税额（`slip_vat`，`choices.slip_suggestion`） | 本批补（已做）：改经 `propose`（结果不变，只认按历史定下的） |
| ERP | MR.ERP 导入菜单 / 主档默认值（`precheck.mrerp_needed`） | — | 已一致（两边都不预选） |
| ERP / Cowork | 代录子菜单、中途选择框（`menu_item` / `dialog_item`） | — | 已一致（只认记住的） |
| ERP / Cowork | 代录开始卡并进引导（`express_operator.guide_start`：再录一次、结果不明、换月份、票面不是本月） | — | 已一致（共用一份，「做不做」类不预选） |
| Cowork | `precheck_source._policy_item` 录不录 / `_goods_item` 入账方式 / `_stock_group_item` 存货科目组 | — | 已一致（经 `propose`，第二批已做） |
| Cowork | `_book_item` 待选账套 / 方向题 / `document_payment_item` 这张单的现赊 / LINE 归不上公司的票问账套 | — | 有意不同（只 Cowork；记住的、单上人定的或「做不做」类，不预选） |
| Cowork | MR.ERP 推前设置（`guided.push_setup.items`） | — | 已一致（同 ERP，不预选） |
| Cowork | 存货对照题（卡片，`choice_items`，没声明过账类型的行） | — | 本批补（已做）：大存货表也把「新建存货」「记费用」列成固定选项；推荐经 `propose` 按行（品名配得上费用科目推荐「记费用」） |
| ERP / Cowork | LINE 出卡前按行追问（ERP `integrations/line_items`、Cowork `line/items`） | — | 已一致：两边三个按钮（新建 / 只记账·记费用 / 选已有），都不标推荐 |

**按行推荐的判法**（`preselect._line`，两边同一个）：这家这件以前记成什么（只 ERP：采购单行的 `item_type` / `product`，一次查询，
`operator._line_history`）→ 识别时已对上的物料（只 ERP）→ 品名 + 卖方名配得上费用科目（`account_suggest`，不另立关键词表；配上的科目
也就是后面费用科目题的第一条建议，因为那道题用同一个函数配同样的品名）→ 识别出的服务行（只 ERP）→ 新建。只标推荐、不勾选，依据词条
「科目名称对得上」/「按 Express 历史单据」，不新增文案。ERP 按名称配科目要有 Express 科目表（按单据日期的账套），没接 Express 的公司只按历史 /
识别结果。

**行为变化清单**

| 产品 | 题 | 旧 → 新 | 原因 |
|---|---|---|---|
| ERP | 收单「ERP 物料」 | 卡上只有推荐的那一项 +「其他」→ 固定列「新建并入库」「只记账」，「选已有」搜索 | 与 LINE 一致，服务行到得了费用科目题 |
| ERP | 收单「ERP 物料」推荐 | 识别结果（已对上的物料 / 服务行 → 只记账 / 否则新建）→ 先按这家历史，再已对上的物料，再按名称配费用科目推荐「只记账」，再识别的服务行，再新建 | 统一分派，历史优先于名称 |
| ERP | 收单仓库 | 不变：只在单仓时预选（原定推荐主仓，第二轮审查按用户 09-24「不要默认仓」撤回） | 同 #8 |
| ERP | 收单付款 | 判法不变（记住的 → 到期日晚于单据日期 = 未付 → 采购「现金」、销售不预选）；预选项下多了依据「按规则判断」 | 并进分派；票种不交（有意不同） |
| Cowork | 付款（现 / 赊） | 付款判定漏斗判不出 → 不预选；现在票面有到期日且晚于单据日期 → 预选「赊」 | 与 ERP 同一个分派（到期日规则两边共用；ERP 的「采购兜底现金」只 ERP 给） |
| Cowork | 存货对照（没声明过账类型的行） | 一律预选「新建存货」→ 品名配得上费用科目时预选「记费用」（依据「科目名称对得上」） | 同 ERP「只记账」推荐 |
| Cowork | 存货对照（大存货表） | 只有预选值 + 搜索 → 另列「新建存货」「记费用」固定选项 | 同 LINE 按钮 |

**没做到**：LINE 按行追问两边都还不标推荐（按钮固定顺序）；ERP 销售收单行没有历史（只看采购单行）；推荐「只记账」时没有把配上的科目
另行带给后面的费用科目题（那道题用同一个函数、同样的品名，配出来的第一条是同一个）。真机没测：ERP 收单卡（运输费票）、Cowork 大存货表的按行题。

### 第四批：LINE 按行追问标推荐、ERP 销售行历史（12-04）

- **LINE 按行追问标推荐**（ERP `integrations/line_items._question`、Cowork `line/items.first_question` / `_row_question`）：每行推荐来自
  同一个分派（ERP `operator.line_choice` → `line_proposal`；Cowork 推送侧 `line_items.rows` 带上 `service._choices` 给的 `preselect`），
  标法沿用 `write_precheck.line_ask`：**推荐项排第一个按钮**，不另加字（line_ask 也只排序、不在标签上加「推荐」，复用同一口径、不新增
  文案），不预先选中、没点不往下走。
  - 「全部…」那条：两产品同用 `preselect.common`——每行推荐一样排那个「全部…」（ERP「全部新建并入库 / 全部只记账」，Cowork「全部
    新建存货 / 全部记费用」）；每行都有推荐但不一样排「逐项选择」；有的行没推荐不改顺序（不猜）。
  - 逐项：推荐的那个排第一（ERP 推荐已有物料时排「选已有物料」）。
- **ERP 销售收单行历史**：`operator._line_history` 与采购对称，看这家客户以前的销售单行（`ERP Sales Document Line` 的 `item_type` /
  `product` / `description`）。销售单头不存税号：按挂的客户档 `ERP Customer.tax_id`（13 位），没有按单头买方名称。
- **已知（前提不满足）**：ERP 按名称推荐「只记账」要有 Express 科目表（按单据日期选的账套）；没接 Express 的公司、选不出账套的票没有
  科目表，只能按历史与识别结果推荐，按名称这一步做不到。

**LINE 按钮行为变化**

| 产品 | 题 | 旧 → 新 |
|---|---|---|
| ERP | 新物料整批 | 固定「全部新建并入库 / 全部只记账 / 逐项选择」→ 推荐的排第一（每行一样排对应「全部…」，不一样排「逐项选择」，有行没推荐不变） |
| ERP | 逐项 | 固定「新建并入库 / 只记账 / 选已有物料」→ 推荐的排第一 |
| Cowork | 存货对照整批 | 固定「全部新建存货 / 全部记费用 / 逐项选择」→ 同上规则排序 |
| Cowork | 逐项 | 固定「新建存货 / 记费用 / 选已有存货」→ 推荐的排第一 |

真机记录 | erp.line.postback.erp_item | 2026-12-05 | 7d2605d10 | 三星 ERP-TEST + 测试机1 | 通过 | 拼车第 8 任：R8T-1205-01（新卖方运输票）出按行追问，「全部只记账」排第一 → 点 → 科目推荐 ค่าขนส่งเข้า 排第一 → 复核卡只记账 → 保存成功 HP691205-001，读回 70EXP\TEST APTRN 第 64 行、新建 APMAS、STCRD 52-02-00-00、GL 平衡；R8T-1205-02 同卖方同品名不再问行与科目 → HP691205-002，沿用同一对方档、GL 平衡

## 12-05 第 5 格定因与修复（7d2605d10）
- 定因：`products/line_rules.decide` 把「识别说服务 / 费用票」当已定（decided=True），LINE 按行追问与 CC 引导卡都跳过，卡上直接「只记账」，违反「推荐只排第一、要人点」。
- 修法：这两种只推荐（decided=False，「只记账」排第一）；人点一次按 公司×方向×对方×品名 记住，下次同对方同品名不再问。人记过的、认出的物料、Express 非库存品、不可抵税行照旧算已定。
- 同类核对：ERP LINE（line_items）、CC 引导卡（operator.intake_items）、开始前重认（_rematch）都读同一个 decided，一处改全；Cowork 按行物料题走共用卡片（预选项必须人点），本来一致；ERP 网页单据页每行勾选由人提交，不受影响。
- 顺带：本分支新加按行推荐后 LineItems 测试替身没接上，候选离线 18 个 ERROR → setUp 默认推荐为空。


### 第五批：桌面版会拒写、问一次就能写的题，所有人在场的入口都问（12-04）

**定因**（真机：Cowork LINE 进项文具票，新卖方、赊账，只问了科目、付款，保存回「失败 · 服务品进项税口径未定」）：共用写账规则出服务品
进项税口径题的门槛是 `ask_service_vat or guided`——只有 ERP 写死 `ask_service_vat=True`，Cowork 只在 CC 对话（引导模式）问；LINE、网页
复核、人点的推送都不问，CC 桌面版写赊购单按历史判不出就拒写 `SERVICE_VAT_BASIS_CHOICE`（`companion/dbf_writer.py` →
`service_vat.for_purchase`）。main 同样。

**改法**
- `choices.resolve`：`ask_service_vat` 参数删除（ERP `prepare` 跟着简化），服务品进项税口径不分入口都问。判据抽成
  `choices.purchase_basis_inputs`，对齐桌面版：
  - 有税：票面税额 > 0（或有免税行），**且映射器不走费用车道**（`_expense_lane`：选过的小票抵不抵 → 人工钉的货 / 费 → 票种决策表
    `purchase_treatment`；走费用车道载荷税额是 0，桌面版不按口径写）；
  - 现购：人定 / 选过的现购、付款判定漏斗判已付；漏斗判不出时账套默认单别 HP（同映射器）；
  - 有服务品：没有明细、明细对账状态不是 ok（桌面版不写明细；票面没有税前额时按「合计 − 税额」算，同映射器）、有没声明成库存的行。
  - 主档没报口径串 `srv` 的旧版 CC 桌面版照旧不问、交桌面版按历史定（服务端拿不到历史）。
- 销项服务品税口径（`_sales_service_vat`）不动：桌面版 `for_sale` 不拒写（没选就写 1）。
- A9 同名档去掉引导门槛（第二轮审查更正：桌面版**完全同名直接用已有档、不拒写**，只有名称相近、不完全相同才拒写 `*_DUP_SUSPECTED`；判法改成与桌面版一致，见文末）。
- Cowork 复核页 `targets.js`：服务品口径题按「权责制 / 收付实现制」两个固定选项出（已有词条 `cowork.choice.accrual` /
  `cowork.choice.cash_basis`；原来会落到科目表下拉）。服务端记答案本来就认（`service.save_choices`）。

**`choices.py` 里只在引导模式问的题清点**

| 位置 | 题 | 结论 | 原因 |
|---|---|---|---|
| A9 疑似重复 | 对方档：没有同税号档、名称相近但不完全相同（完全同名桌面版直接用、不问） | 去门槛（已做） | 不问桌面版拒写 SUPPLIER_DUP_SUSPECTED / CUSTOMER_DUP_SUSPECTED |
| A1 进项付款 | 付款状态是别的值也问 | 保留 | 不问照映射器默认 RR 写，桌面版不拒写 |
| A3 进项服务口径 | 服务品进项税口径 | 去门槛（已做） | 不问桌面版拒写 SERVICE_VAT_BASIS_CHOICE |
| A12 销项付款 | 销项没有付款信号 | 保留 | 不问照票面 / 默认 IV 写，不拒写 |
| 销项服务口径 | 销项服务品税口径 | 保留 | 桌面版 `for_sale` 不拒写 |
| A6 多仓 | 默认仓（`ask_location or guided`） | 保留 | 不问照写主仓，不拒写；人在场的入口本来就传 `ask_location` |
| A14 收入科目 | 销项收入科目 | 保留 | 不问照连接默认收入科目写，不拒写 |
| A7 明细对不上 | 怎么录 | 保留 | 不问时服务端准备那一步停下交人（不是桌面版拒写） |

**桌面版「要人处理」拒写码归类**（`tests/test_desktop_refusals_asked.py`，新码不归类就红）：问一次就能写的——对方档分店不明 / 疑似重复
（party）、服务品口径（service_vat）、存货科目组不合格（`stock_acc_group.new_item_group` 停在要人选）——在不传 `guided` 时都出题；其余
标明是「要在单据 / Express 里改」「收款单」或「只在引导式载荷 21 里出现（引导卡按回执出题）」。服务品口径另有逐例契约测试
（`tests/test_companion_contract.py::ServiceVatAskedWhereTheDesktopRefuses`）：432 例票面 × 映射器出的载荷，服务端出不出题 = 桌面版拒不拒写，
其中 20 例要问。

**行为变化**

| 入口 | 旧 → 新 |
|---|---|
| Cowork LINE / 网页复核 / 人点的推送 | 赊购、有服务品、这本账套历史定不了口径的进项票：不问、存下去在电脑上拒写 → 出题问一次（按「这本账套 × 这家供应商」记住） |
| Cowork 定时任务 / 自动推（无人在场） | 同样的票：推到电脑才失败 → 准备时就停在「要人选」（`choice_needed`），结果相同、提前停 |
| Cowork / ERP 全部入口 | 没有同税号档、有同名档：只有 CC 对话问、其余推到电脑拒写疑似重复 → 都出题 |
| ERP | 服务品口径：原来就问；判据更准（走费用车道的、账套默认单别 HP 且票面判不出现 / 赊的不问；明细对不上的库存行单要问） |

真机记录 | cowork.line.postback.precheck | 2026-12-04 | 406cdcce9 | 未上真机 | 没测到：待拼车（Cowork LINE 赊购服务票出口径题） |
真机记录 | cowork.page.intake | 2026-12-04 | 406cdcce9 | 未上真机 | 没测到：待拼车（Cowork 网页复核页口径题两个选项） |
真机记录 | erp.cc.write | 2026-12-04 | 406cdcce9 | 未上真机 | 没测到：待拼车（ERP 回归：赊购服务票照旧问口径，走费用车道的不再问） |

### 第二轮审查修复（891a32a67..cbfb6c32b，12-04）

| # | 问题 | 处理 |
|---|---|---|
| 1 | A9 同名档判据与桌面版不一致：桌面版没有同税号档时**完全同名就用已有档**，只有名称相近才拒写 | 共用规则 `choices.suspected_duplicates` 照桌面版 `master_create._find_code` / `_find_suspected_dup`：有同税号档不查；完全同名（去法人前缀、空白归一）不问；名称归一相同或相似度 ≥ 0.90 才问。法人前缀表、阈值与桌面版一致。契约测试 `PartyDuplicateAskedWhereTheDesktopRefuses` 从桌面版源码取出这两个函数本身跑（读表换替身），与 `resolve` 逐例比 |
| 2 | 对方档「新建」按对方记住，以后每张都带 `confirmed_new` 建重复档 | 记住的「新建」只在账套里还没有这一档时生效；已有（同税号唯一 / 同税号同分店唯一 / 没有税号时完全同名）就按档用、不带 `confirmed_new`。已知：第一张写完、主档还没读回之前的第二张仍会新建（电脑读回主档前服务端看不到新档） |
| 3 | 新契约类写在 `if __name__ == "__main__"` 之后，CI 跑不到 | 移到前面，`python3 tests/test_companion_contract.py -v` 能看到它 |
| 4 | 行推荐把卖方名交给科目建议，卖方是加油站时整张单的商品行都推荐「只记账」 | 行推荐只用这一行的品名；费用科目题自己的建议照旧用卖方名 |
| 5 | 口径判据两处没对齐映射器 | 费用车道直接调映射器的 `field_rules.lane_verdict`（先规整票面）；票面缺税额按「合计 − 税前额」；判「有没有服务品」用存货对照已定的行类型（服务口径这一题挪到存货对照、明细对不上之后判）。契约测试补「缺税额」「没声明、记成库存品」两类 |
| 6 | ERP 行历史 | 只算已提交的单（草稿、作废不算）；推荐的物料已停用就不推荐那件；品名键空白归一、不分大小写；科目历史的科目码先去空格再分组 |
| 7 | 主仓推荐与「不要默认仓」冲突 | 主会话定 B：ERP 多仓不推荐默认仓（收单仓库题、写账前置判定 #8 都是），单仓照旧预选；对拍测试里 location 列为有意不同 |

**已知**：~~Cowork（Express 多仓账套预选主仓）与 ERP（多仓不推荐）默认仓口径不同，待用户定是否统一。~~ 用户 12-04 定「都不推荐默认仓」，已统一（见下一节）。

### 对方「新建」的窗口期（12-04，第二轮审查第 2 条的剩余部分）

**评估**：CC 桌面版写成回执本来就带回这张实际用的对方码（直写回执顶层 `party_code`，代录回执 `meta.operator.masters` 由
`common.sanitize_push_meta` 补成同一个键，`common.written_codes` 两产品同用）——不用改 CC 桌面版、不用发新版，本批做了。

**改法**
- 共用层 `choices.written_new_party(记忆, 载荷, 回执码)`：载荷对方块带 `confirmed_new`、回执带回码时，记忆里同一对方（13 位税号 + 分店，
  或名称，同 `party_subject` 的键）记成「新建」的那几项 → 改记成这个码。两产品收写成回执时都调：ERP `push.job_changed` →
  `written_new_party`（按公司记忆）、Cowork `push.native.completion.success` → `_written_new_party`（按连接 + 账套记忆）。
- 共用 `resolve`：记过「新建」、这张单的对方档已挂上码（ERP 收回执时 `link_party` 挂到 ERP 供应商 / 客户上）时按这个码写，不带 `confirmed_new`。
- Cowork：记忆改成码后，主档读回前这个码还不在目录里，`resolve` 不套用、也不再带 `confirmed_new`，CC 桌面版写的时候按税号 / 同名查到
  第一张刚建的档（桌面版直接读账套表），不再建重复档；主档读回后按码用。

**仍有的窗口**：第一张还没写成（排队中、电脑在写）时第二张已经交出去的，两张都带 `confirmed_new`——写成之前服务端不知道码。要彻底
消除得让桌面版在 `confirmed_new` 时先按税号 + 分店查一次刚建的档（改 `companion/src/companion/dbf_writer.py` 建档前的查找、发 CC 桌面版
新版，约 1 小时 + 发版），记进下一批。

### 默认仓两边都不推荐（12-04，用户原话「都不推荐默认仓」）

- 改在共用一处：`preselect.location` 多仓不推荐、不预选，只有一个可选仓时就是它；共用写账规则出仓库题时题上不再带主仓（`current` 空）。
  ERP 原来在适配层单独清掉的那一支删掉（已在共用层）。
- Cowork 跟着变：Express 多仓账套的默认仓题——CC 卡、LINE（不再把主仓排第一，照账套顺序）、代录开始卡、复核页 `targets.js`（默认值取
  题上的 ``current`` / ``preselect``，两者都空了）——都不预选、不推荐。
- **写入兜底不变、与推荐分开**：不出题的入口（自动推、定时任务，不给 `ask_location`）照旧写主仓——没定仓的行不带仓码（`_locations` 的
  ``picked`` 只放非主仓），CC 桌面版写 ISINFO.MAINLOC。那是写入时的兜底值，不是卡上推荐，这次不动。
- 对拍：仓库题从「有意不同」白名单移出，改回两边对拍（多仓两边都空、单仓两边都是那一个）。

| 入口 | 旧 → 新 |
|---|---|
| Cowork CC 卡 / 代录开始卡 / LINE 出卡前问题 | 多仓账套默认仓预选主仓 → 不预选、不推荐 |
| Cowork LINE 按行追问后问仓 | 主仓排第一个按钮 → 照账套顺序 |
| Cowork 复核页 | 默认值主仓 → 没有默认值 |
| ERP | 不变（第二轮审查起已经多仓不推荐） |

### 后台也不再悄悄写主仓（12-05，用户原话「a吧，进待处理就好了」）

**改法**：共用 `choices._locations`：多仓账套（在用的仓 ≥ 2）里一行定不了仓——行上没带（Cowork 复核页 ``location``、ERP 每行自带的
``loccod``）、这件东西没记过、账套也没有旧的默认仓记忆——**每个入口都出题、按这一行问**（归类键同存货对照 `item_subject`，答了按这件
东西记住；不预选）。`ask_location` 参数删掉（Cowork `decide.decide` / `service._decisions` / `choices_view` / `_choices`、文件夹收单
跟着简化；11-08「不问就写主仓」作废）。不出题的入口因此停在「要人选」（choice_needed:location）进待处理，同批别的票照常往下走。
单仓照旧直接写主仓；记过的、单据自带的照用；旧的整本账套默认仓记忆（``*``，12-05 以前答的）照旧认，不再出这种题。
还在问存货对照的行这一轮不问仓（答了才知道是不是库存行），答完重判再问。ERP 弹窗补上「仓库」题名（已有词条 Warehouse）。

**入口清单**（原来不出题、写主仓的 → 现在）

| 产品 | 入口 | 原来 | 现在 |
|---|---|---|---|
| Cowork | 自动推（网页上传 / LINE 扫描，`push.automation.sweep` → `prepare(automation=…)`） | 写主仓 | 进待处理（choice_needed:location） |
| Cowork | 定时任务 / 文件夹收单（`folder_intake.push`） | 写主仓 | 进待处理，同批别的票照推 |
| Cowork | 人点的推送、复核页、CC 卡、代录开始卡、LINE 出卡前问题 | 问一次整本账套的默认仓（预选主仓） | 按行问、不预选 |
| Cowork | LINE 一键确认 / 同意写入计划 | 照卡上预选（主仓）写 | 卡上不再预选，没答的仓题留下（计划不写这张） |
| ERP | 单据写账（网页提交、自动写账、CC 直写、代录） | 每行自带仓（loccod），不涉及 | 不变：行上带的仓照用；只有行上没带仓、Express 账套多仓时才问（原来这种行写主仓） |
| ERP | 收单记录（LINE / CC）、待处理 | 收单仓库题已是多仓不推荐 | 不变 |

**行为变化**：上表「原来写主仓」的几行，现在停在「要人选」进待处理；待处理（两产品同一张判定卡、Cowork 复核页、ERP 单据页）当场选了
按这件东西记住、照原写入路径重推，下一张同一件东西不再停。

真机记录 | cowork.express.push | 2026-12-05 | 15ec925cd | 未上真机 | 没测到：待拼车（定时任务遇多仓未记仓的票进待处理、当场选后写进测试账套） |

**闸门修复（12-05）**：回执改写「新建」对方的记忆改成加锁比对：ERP 加锁读出记成「新建」的那几项（`choices.locked_values`，`SELECT … FOR UPDATE`），
只改此刻仍是「新建」的（`choices.replace`）；Cowork `push.choices.record` 新增 ``only_if``，加锁读出后仍是「新建」才改。同时来的回执、期间
有人改选过的都不覆盖。口径判据「账套默认单别 HP 算现购」只判、不往载荷填默认值（不再写 ``or "RR"``）。

### 真机（12-05，拼车窗口回报）

真机记录 | cowork.line.postback.precheck | 2026-12-05 | fb63dcd5c | 三星 SM-A146P（LINE 中文）| 通过 | Cowork-test → 采购销售录入 → Express → 70EXP · 9.ข้อมูลทดสอบ → 进项 → 新卖方文具票 R7U-1204-01（1,500 + 105）→ 科目题第一个按钮推荐 วัสดุสิ้นเปลือง → 服务税口径题（权责 / 收付实现）选权责 → 付款赊账 → 中文复核卡保存 →「成功 · RR691204-004」→ Express 读回 70EXP\TEST APTRN RR691204-004 供应商 ว012 参考号 R7U-1204-01
真机记录 | cowork.page.intake | 2026-12-05 | fb63dcd5c | 本机浏览器（Cowork-test 网页）| 通过 | 录入复核 R7T-1204-04 选择框三题：付款赊、科目 52-07-00-00、服务品口径权责 → 推送成功 ฿1,605

ERP 多仓仓库题无推荐：通过（12-05，fb63dcd5c，มานะชัยบริการ 两仓，题上无推荐）。行 id 未指定，先记在这里，不算作某一行的真机记录。

### 拒写后当场答的闭环（12-05，主会话定本批修）

**现象**：CC 桌面版按「相似供应商」拒写（SUPPLIER_DUP_SUSPECTED）后，Cowork LINE 卡「编辑」进 LIFF 编辑页只有红字原因、没有选
「该供应商 / 确认新供应商」的控件；网页录入工作台点 ยืนยัน 也不出选择框。原因：服务端目录还没读回电脑那边刚建的相近档，写账规则判不出要问，
判定没有这一题，各入口也就没得选。

**改法**
- 共用 `choices.refused_party_question` + ``PARTY_REFUSALS``（疑似重复、同税号分店认不准，四个码）：上次以对方档拒写、这一轮写账规则没问
  对方档时，补出对方档题——同税号的档 → 疑似重复判法 → 名称包含 → 都没有给整张对方表（大列表走搜索），末尾「新建」。归类键同 `resolve`，
  答了按既有口径记住（选已有照档写；「新建」带 confirmed_new，账套里有了这一档后按档用、写成回执改记成码）。
- Cowork `push.application.service._decisions(refused=)`：票上记的拒写码（`_refused`：最近一次没推出去时 ``[CODE] …``）交进来；准备推送、
  复核页 / 录入工作台选择框（`choices_view`）、CC 卡 / LINE 出题 / 待处理（`precheck_source` 经 `_choices`）、自动推判定（`assess`）都经它，
  所以这些入口都出这一题、自动推也停在「要人选」。
- 同类：存货科目组不合格（STOCK_ACC_GROUP_UNFIT）拒写后，Cowork `_choices` 照样出存货科目组那一题（账套没记过组时），同 ERP。
- ERP 原来就有（`api.blocked_needed` → `prepare.party_needed` / `group_needed` / `service_vat_needed`，单据页「选一次」、判定卡同一出口）。

**桌面版「问一次就能写」的拒写码，拒写后能不能当场答**

| 拒写码 | Cowork | ERP |
|---|---|---|
| SUPPLIER / CUSTOMER_DUP_SUSPECTED | 本批补（已做）：补出对方档题 | 已有（`party_needed`） |
| SUPPLIER / CUSTOMER_BRANCH_AMBIGUOUS | 本批补（已做）：同上（同税号的档列出） | 已有 |
| SERVICE_VAT_BASIS_CHOICE | 已有：12-04 起写账规则不分入口都问（服务端有口径串时）；主档没报口径串的旧版 CC 桌面版拒写后仍出不了题（服务端拿不到历史） | 已有（`service_vat_needed`） |
| STOCK_ACC_GROUP_UNFIT | 本批补（已做）：照样出存货科目组题 | 已有（`group_needed`） |

**没做到**：Cowork LINE 卡「编辑」进的 LIFF 编辑页本身仍不渲染选择题（那一页只改票面）；LINE 上当场答走「保存」→ 停在「要人选」→ 卡片
出题（`line.ask` 同一份判定），或在网页待处理 / 复核页答。若要 LIFF 页里直接出选择框，要在 LIFF 编辑页接判定卡（另排）。
