# 需求影响评估：写入前按选中账套认主档（不再押在「主档同步已完成」上）

- 基线：origin/main = `0d410358e`（2026-11-30）。只读阶段，未改代码。
- 标记：【证实】= 读代码确认；【推断】= 有代码依据、没拿数据核；【待核】= 等真机窗口副本只读结果。

## 0. 需求原文与理解

- 来源：11-30 夜云端真机（`~/pearnly-devtools/handoff-1130/express-cloud-真机-1130/新建商品循环-现场.md`）。
  ERP 公司 Z1 连着云端 Express 账套 TEST，票上 05-ACER-52X 在 Express 存货里本来就有，CC 却预选「新建商品并入库」。
  用户：同步问题改过好几版一直头疼；同意「CC 的判断不再押在同步必须已完成上——ERP 里没有时按本对话选中账套已读回的 Express
  主档去认，认出就用并补进 ERP；认的时机改为开始写入前现算，后到的主档也能认上；同步只当优化」。
- 我的理解：接 Express 的 ERP 公司，所有「票上这一行 / 这个对方对 ERP 哪条档」的预选，在 ERP 认不出时，用**这张单将写进的那本账套**
  已读回的主档（facts）再认一次；认出就按「公司 + Express 编码」认领或补建那一条 ERP 档。认的时机从「识别完那一刻」扩成「开始写入前再现算」。
- 不在范围：
  - 「预选算不算定」「代录任务交单后能否再写」两个缺陷（A1 / B），在 `pearnly/write-plan-preselect-and-retry` 由 local_bfb95212 修。
  - C3（非现用账套也整套落 ERP 主档）默认不做，只写利弊（第 4 节末）。
  - MR.ERP：主档整读、落库口径不同（`mrerp.masters`），本次不动。
  - Cowork：没有 ERP 主档这一层（见 1.4），不动。

## 1. 现状：三类主档各在哪一刻认、查哪里、存哪

### 1.1 商品（行物料）【证实】

| 入口 | 何时认 | 查哪里 | 结果存哪 | 之后会不会重认 |
| --- | --- | --- | --- | --- |
| CC 对话放票（直写 / 代录，`source=cc`） | 识别完：`integrations/intake.py:263 _keep_result` → `:275 line_items.prepare` → `line_items.py:101 line_memory.suggest` | 本公司 ERP：记忆 `line_memory.py:57/63` → `:76 matched`（条码 / 编码 `products.service.find`，品名 `selection.match_product:102`） | `ERP LINE Intake.line_choices.lines[i]`（`decided` / `product` / `new`） | **不会**。之后只有人作答 `operator.py:688 apply_intake_answers` 改；开始前卡片 `operator.py:578 intake_items` 只读 `line_choices`，未定行一律出「新建」预选（`:605`，来源 RULE） |
| LINE 收单（`source=line`） | 同上（同一个 `_keep_result`） | 同上 | 同上；未定行在出卡前追问（`line_items` 的 rows 步骤） | 不会 |
| 网页上传识别 | `purchasing/recognition.py:217`、`sales/recognition.py:85` → `line_memory.fill` | 同上 | 填进返回给表单的行 | 表单提交时没 `item_type` 的行再 `fill` 一次（`purchasing/entry.py:215`、`sales/entry.py:221`） |
| 提交入账（各入口共用） | `products/purchase.py:30`、`products/sales.py:25`、`sales/entry.py:294` | ERP 品名 `match_product` | 认不出的入库行随单**新建 ERP 物料**（无 Express 码） | — |
| 写账准备 / 前置判定 | `push.py:247 _matched_product`（只认 ERP，不建） | ERP | 不存 | 每次现算 |
| **Express 那一侧**（写进哪个存货） | 写账准备 `prepare.py:186` → 共用 `express_rules/push/choices.py:332` | **账套已读回的 facts**（`reported_products`）：行上有 Express 码照码写；没码按品名，**Express 有同名存货就不问、CC 桌面版照名取** | — | 每次现算 |

结论【证实】：ERP 这一侧只在识别那一刻认一次、只查 ERP；Express 那一侧本来就按 facts 现算、不依赖落库。本例里 ERP 侧出「新建」，
Express 侧其实会照名对上 05-ACER-52X——「新建」只会在 ERP 多建一件无码物料，写完 `push.py:894 link_products` 再挂上 Express 码。
若之后现用账套落库，`masters._mine` 按码认它，不重复；但若落库先到而 `link_products` 见本公司已有同码档，就留下两件同名物料【推断】。

### 1.2 供应商 / 客户【证实】

| 入口 | 何时认 | 查哪里 | 认不出时 |
| --- | --- | --- | --- |
| CC / LINE 收单 | 收单时不认（`party = FROM_DOCUMENT`，`intake.py:740`）；销售票按税号预选客户 `intake.py:470` → `sales/recognition.py:93 _customer` | ERP `selection.match_party:32`（税号 + 分店优先，再名称） | — |
| 提交入账 | `purchasing/entry.py:35 _supplier`、`sales/entry.py:104` | ERP `match_party` → 同税号无码档 `unlinked_party` | 按票面**新建 ERP 对方档**（归这家公司、无 Express 码） |
| Express 那一侧 | 写账准备 `choices.resolve` | facts（`reported_suppliers / customers`），同税号几条才问（`prepare.py:137 party_needed`） | 写进后 `push.py:864 link_party` 给新建的 ERP 档挂码 |

结论：对方档在卡片上**没有**「新建」这道 ERP 侧的题，用户看不到本例这种错；代价是 ERP 先多一条按票面建的档（地址、名称取票面），写进后才挂码。
同一套病根（只查 ERP），症状轻。

### 1.3 各入口是否同一套

- 商品：CC 直写、CC 代录、LINE 同一条（`line_items.prepare` + `line_choices`）；网页走 `line_memory.fill`，同一个 `suggest`。【证实】
- 对方：所有入口提交时同一个 `_supplier` / 客户认法。【证实】
- 账套怎么选：写账准备 `target.pick(company_row, 单据日期, conversation.wanted(company_row))`（`prepare.py:193`）——CC 对话 / 代录任务里是本对话账套，
  网页 / LINE 按单据日期选。识别那一刻的预选**没有**按这本账套取任何东西。【证实】

### 1.4 Cowork【证实】

Cowork 没有 ERP 物料 / 对方档这一层，推送直接按账套 facts（`connections/account_masters.py`，`pool.facts`）走同一个 `choices.resolve`，
且别的账套读过 30 分钟后用到时后台重读（`REREAD_AFTER`）。不受本缺陷影响，不改。

### 1.5 全部主档类别清单（主会话 11-30 更正范围：不止三类）

来源：CC 桌面版 `companion/src/companion/express_masters.py:253 collect`（一次读回的全部键）+ 服务端各处 `facts` / ERP 表的用法。【证实】
「CC 用到」= ERP 侧（识别预选、开始前卡片、提交）与 Express 侧（写账准备 `choices.resolve` / 收款 / 库存单）。

| # | 类别（Express 表） | 读回键 | 落到哪 | CC 在哪一刻用 | 同步没到 / 读失败时现在的表现 | 归类 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 商品 STMAS | `products` | 现用账套 → ERP Product（`masters._products`）；facts | ERP 侧：识别完预选一次（`line_memory`）、提交认不出新建；Express 侧：写账时按 facts 照码 / 照名 | **ERP 侧提「新建」**（本例）；Express 侧 facts 空则按名也对不上、会问存货 | A：ERP 有镜像，要改 |
| 2 | 客户 ARMAS | `customers` | 现用账套 → ERP Customer；facts | ERP 侧：销售识别按税号预选、提交认不出按票面新建；Express 侧 facts 认对方档 | ERP 多建一条按票面的档，写后挂码；facts 空则 Express 侧当新客户 | A |
| 3 | 供应商 APMAS | `suppliers`（带 `srv` 服务品税口径） | 现用账套 → ERP Supplier；facts | 同客户；`srv` 只在 Express 侧判服务品进项税 | 同客户 | A |
| 4 | 仓库 ISTAB 21 | `warehouses` + `settings.mainloc` | 现用账套 → ERP Warehouse（挂公司、带 Express 仓码） | ERP 侧：开始前卡片 / LINE 问仓只列 ERP 仓；写账时 ERP 仓 → Express 仓码，没码停「仓库在 Express 里没有对应」（`push.py:363`），落库后 `requeue_unmapped` 才放行 | **写账停下**，要等落库 | A |
| 5 | 各仓结存 STLOC | `stock` | 现用账套 → ERP 库存调整流水 | ERP 库存页 / 盘点显示；写账不按它判 | ERP 结存旧；不影响写账判定 | C：只是镜像，不改 |
| 6 | 公司资料 ISINFO（名称、地址、电话） | `settings` | 现用账套 → ERP Company | 打印抬头 | 抬头旧 | C |
| 7 | 单位 ISTAB 20 | `units` | 落库时拼进商品单位表；facts | Express 侧按 facts 认单位、包装换算（`book_questions.item_units`） | 随 #1 | B：已按账套现取 |
| 8 | 部门 ISTAB 50 | `departments` | 只存 facts | Express 侧部门题、收款默认部门 | 按 facts | B |
| 9 | 会计科目 GLACC | `facts.accounts` | 只存 facts | 费用 / 收入 / 存货科目题、核科目 | 空列表时写账规则**不核科目**（`facts.py` 说明） | B（受 C0 影响） |
| 10 | 默认科目 ISINFO 6 个 | `facts.mapping` | 只存 facts | 写账默认科目 | 按 facts | B |
| 11 | 存货科目组 ISACC | `facts.catalog.isacc_candidates` | 只存 facts | 新建存货的科目组题（`prepare.group_needed`） | 按 facts | B |
| 12 | 逐行 VAT 开关 | `facts.vat_initem` | 只存 facts | 收银日汇总等写法 | 旧版没有给 None，照旧口径 | B |
| 13 | 负库存设置 ISINFO / 每品 NEGALLOW | `settings.negallow/negauth/chkneglev`、`products[].negallow` | 只存 facts | 开始前判负库存（Express 规则） | 按 facts | B |
| 14 | 收款类型 / 银行 ISRUN ZR + BKMAS | `receipt_types` | 只存 facts | 收款单方式、科目 | 旧读回缺此项 → `stale_for_collection` 要求重读（已有判据） | B |
| 15 | RE 单据簿 ISRUN | `receipt_run` | 只存 facts | 收款单号前缀、下一个号、默认部门 | 按 facts | B |
| 16 | 销售员 OESLM | `salesmen` | 只存 facts | 收款单销售员 | 按 facts | B |
| 17 | 现金科目 ISINFO.ACCNUM00 | `cash_account` | 只存 facts | 收款现金科目 | 按 facts | B |
| 18 | 商品组 / 税码 / 售价 2–5 / 标准成本 / 盘点单位 | `products[].group/vatcod/prices/std_cost/count_*` | 售价 1 落 ERP，其余只在 facts | Express 侧写法 | 按 facts | B |
| 19 | 付款期 PAYTRM | `customers/suppliers[].payterm` | 只存 facts | Express 侧 | 按 facts | B |
| 20 | 主档变化标记 | `mark` / `ar_mark` | ERP Company | 决定要不要重读 | — | 不涉及 |
| 21 | 领用 / 调整单据簿 ISRUN OU/JU | 另一请求 `_stock_book_list` | — | 库存单 | 按读回 | B |

MR.ERP（`mrerp/masters.py`）：服务端整读客户 / 供应商 / 物料 / 单位 / 仓库 / 按仓结存，**全部落 ERP**（选的那本账套），不存 facts；写账按 ERP 档的 MR.ERP 编码。
ERP 侧与 Express 同样只在识别时认一次 ERP，同步没到时同样会提「新建」——归 A 类，但没有 facts 可认，只能按 C0 规矩处理（见 3 节）。

归类：
- **A 类（ERP 有镜像、CC 的判断靠镜像）**：商品、客户、供应商、仓库——今晚一起改（C1 认领 + C2 现算 + C0）。
- **B 类（只存 facts、写账时按本单账套现取）**：单位、部门、科目、默认科目、存货科目组、VAT 开关、负库存设置、收款类型、单据簿、销售员、
  现金科目、付款期等——**已经按账套现取，不用改认法**；只接 C0（该表读失败 / 没读到时不当「没有」）。
- **C 类（纯镜像，不进 CC 判定）**：各仓结存、公司资料——不改。

## 2. facts 与主档同步链路

### 2.1 facts【证实】

- 存法：`express/facts.py:22` 站点私有目录 `private/erp_express_facts/<账套键>.json.gz`，一本账套一份，整份覆盖写（`.part` 后换名）。
- 内容：`customers / suppliers / products / warehouses / stock / settings / facts{catalog, accounts, mapping…} / mark`（CC 桌面版读回原样）。
- 按账套取：`facts.load(book_key)`，键 = 账套键（40 位十六进制，`books.for_company` 那一项的 `key`）。账套键里已含税号 + 分店 + 路径，
  一本账套只属于报它的那组电脑；同一租户里按公司税号 + 分店列出（`target.books_of`），不会跨公司 / 跨租户（facts 在站点目录下）。
- 新鲜度：**没有时间戳字段**，只有文件修改时间。现用账套靠自动同步刷新（标记 10 分钟 / 即时 `live.py` / 每小时兜底）；
  **非现用账套读过一次后不再刷新**（`prepare.py:200`：只在 facts 不存在时 `ensure`）。【证实】

### 2.2 「从连接添加公司」到落库

1. `masters/cc_service.py:604 create` → 建公司 / 接上已有 → `masters.queue`（记「排队中」）。
2. 每分钟 `masters.advance` → `_request(fresh=True)`：读**现用账套**（`target.current`）；同期几本没选过停在 SEVERAL_BOOKS，不读。
3. 电脑读完 → `enqueue sync` → `_sync_once` → `_land(inline=True)` → `facts.save` + `apply`（落客户 / 供应商 / 商品 / 仓库 / 库存）。
4. 写账准备另有一条：`prepare.py:200` facts 不存在 → `masters.ensure` 请电脑读**这张单写进的那本**；读好下一次准备时 `_land(inline=False)`：
   存 facts；只有它是现用账套才排后台 `land`。

### 2.3 读回了却没落进 ERP 的情况

| # | 情况 | 结果 | 性质 |
| --- | --- | --- | --- |
| 1 | 本对话 / 本单账套不是现用账套（同期几本选了另一本；今天不在任何期间时现用 = 期间最晚那本；年度账套、演示账套） | 只存 facts（`masters.py:409`） | 设计（11-13 C3），不是缺陷 |
| 2 | 同期几本没选过 | 自动同步不读（`masters_choice`）；写账准备那本读回后同 #1 | 设计，等人在公司页选一次 |
| 3 | 现用账套、走 `ensure` 排的 `land` 后台任务没跑（队列没登记、进程停、调度暂停） | 停在「同步中」；`advance` 见无任务排回队列重读（`masters.py:144`） | 有自愈；测试副本暂停调度时会一直不落【推断】 |
| 4 | 电脑读失败 | 记失败原因；自动同步不每分钟重发，`sync_all` 只补「无标记或一天没同步」的（`masters.py:187`） | 设计（不刷读）；有标记的公司要等标记变化或 24 小时【推断】 |
| 5 | 落库单行校验失败 | 记 Error Log，跳过这一行（`_upsert`） | 设计 |
| 6 | 非现用账套 facts 读过后 Express 里新增了存货 | facts 不刷新，新存货看不到 | **真缺口**（见 4.3，可选修） |

本例 Z1 是 #1 还是 #3【待核】：真机窗口 local_9803f91e 在副本只读核（现用账套、facts 条数、land 任务、ERP Product）。
不管哪种，「只在识别那一刻认、之后不重认」都会让这张票停在「新建」——这是要修的主因，与 #1/#3 无关。

## 3. 方案

### 统一规矩（按类，不逐类打补丁）

1. 一个取数入口：`products/book_match.py`（名字施工时定）。「这张单写进哪本」只按写账准备同一个式子算；这本账套的主档按表给出
   「可信 / 读取中 / 不完整」状态（C0）和查找函数。A、B 两类都从它取状态，B 类的查找沿用 `facts.load` 不动。
2. A 类（商品、客户、供应商、仓库）同一套认法：ERP 认出 → 用；ERP 认不出且本账套该表可信 → 按编码 / 税号 / 名称唯一认，
   认出就按「公司 + Express 编码」认领或补建 ERP 档（字段函数从 `masters` 落库抽出共用）；该表不可信 → 不提新建，停在读取中并重读（C0）；
   可信且真没有 → 照现状提新建。
3. 时机：识别完预选一次（现状）+ 开始前判定时对没人定过的项现算（C2）。
4. MR.ERP：没有 facts，A 类只能看「公司同步状态」：没同步完成（排队 / 读取中 / 失败）时同 C0 不提新建；同步完成后照现状。

### C1：ERP 认不出时，按这张单写进的那本账套的 facts 认

- 新模块 `products/book_match.py`（物料层；ERP 自有 App，不进 pearnly_core）：
  - `book_of(company, day, session_id=None)`：这张单写进哪本 = 写账准备同一个式子 `target.pick(company_row, day, conversation.wanted(company_row))`；
    CC 收单在后台识别任务里时用 `conversation.for_session(doc.session_id)` 带上本对话账套。不接 Express / 没选出账套 / 没有 facts → None（照旧）。
    **只认这一本**：不在别的账套、别的公司、别的租户里找。
  - `product(line, company, book)`：在 facts 的 `products` 里认：行上的编码 / 条码等于 Express 存货码或条码优先（唯一才认），
    其次品名按共用写账规则同一个规范化（`choices.norm_name`，与 Express 侧「同名就照名取」同一口径）唯一才认；几条都像 → 不认（照旧交人）。
  - 认出 → `claim`：按 `express_company = 公司` + `express_code` 找 ERP 物料（`masters._mine` 同口径，含不换行空格写法）；有就用（停用的启用）；
    没有就按落库同一套字段建一条（从 `masters._products` 抽出「一行 Express 存货 → ERP 物料字段」的函数共用，落库行为不变）。
    建的档带 `express_company`、`express_code`、`express_book`、`ledger=express`、`origin=express`，之后现用账套落库按码认它，不重复。
  - 对方同理 `party(kind, tax, branch, name, company, book)`：facts 里同税号 + 分店唯一 → 认领 / 补建 ERP 对方档（`masters._parties` 抽出的字段函数）；
    几条（Express 里常见旧档改名留着）→ 不认，照现状交写账侧问。
- 接入点（只加一个兜底，不改现有顺序：人选的 → 记忆 → ERP 认出 → **账套认出** → 识别类型 → 新建）：
  - `line_memory.matched` / `suggest` / `fill` 加可选参数 `book`；ERP 认不出时调 `book_match.product`。认出的非库存品照旧走「只记账」（`line_rules` 第 6 条）。
  - `line_items.prepare`（CC / LINE 识别完）、`purchasing/recognition.py`、`sales/recognition.py`（网页识别）、`purchasing/entry.py`、`sales/entry.py`（提交补选）传 `book`。
  - 对方：`purchasing/entry.py _supplier`、`sales/entry.py` 客户：ERP `match_party` / `unlinked_party` 都没有时，先 `book_match.party`，再按票面新建。
  - 仓库：这家公司的 ERP 仓没有 Express 仓码时，按本账套 facts 的仓库表（同落库 `_warehouses` 口径：按仓码、按名称、唯一空白仓认作主仓
    `mainloc`）认领挂码；写账准备 `push.prepare_only` / `send` 判「仓库没有对应」之前先认一次，认出就不停。

### C2：开始写入前现算，后到的主档也认上

- `line_items.refresh(doc)`：对这张还没提交的记录，`line_choices` 里**没人定过**（`decided` 为假、没物料）的行重跑 `suggest(book=…)`；认出了就写回
  （`decided=True`、`product`），没认出的保持原样。人点过的行（`decided` 为真）、记忆 / 认出已定的行一律不碰。加锁读写（同 `apply_intake_answers` 的写法）。
- 调用点：`express/operator.py:361 _intake_precheck` 开头一行（开始前卡片、写入计划、LINE 出卡前判定都经它，`judged=True` 也走这里）。
  写入计划每次都重跑判定，所以「判定 / 写入计划生成时现算」覆盖直写、代录、LINE；主档后到（facts 后存）下一次判定就认上。
- 不另加「落库后扫一遍待提交记录」的后台任务：判定时现算已覆盖，少一条后台路径。

### C0：「读回 0 条 / 读失败 / 没读完」不等于「账套里没有」（主会话 11-30 补，设计要求）

副本事实（真机窗口）：今晚请求 043292c5 读回 customers 0、products 0、suppliers 0、stock 0，而 STMAS.DBF 实有 31 条；Z1 名下 ERP Product 0 条。
读成 0 条的原因由 cloud-stage2-3 窗口查。对本任务的含义：只有 C1 / C2 还不够——facts 里商品是 0 条时 C1 也认不出，照样会退回「新建」。

CC 桌面版现状【证实】：`express_read._rows` 遇到表打不开（`_table` 回 None：文件不在、副本没复制到）**静默回空列表**；
meta 只带 `counts`（各键条数）和坏行数，不说哪张表没读到；服务端 `masters._land` 把 meta 丢掉（`content, _meta = requests.result(...)`）。
所以「读失败 → 0 条」和「账套真没有」在服务端现在分不出。

要求：本单账套的主档处在「不可信」状态时，CC 不按「没有」提新建，而是如实停在「账套资料读取中 / 没读完整」，并发起重读。
- 三种状态（按这本账套、按表：商品 / 客户 / 供应商分开判）：
  - 可信：facts 存在，这张表读成功。
  - 读取中 / 没有：facts 不存在（现状已 `ensure` + hold READING），或读请求在途。
  - 不完整：读回了但这张表不可信。判据：CC 桌面版在结果里按表带读取状态（读成功与否、行数；建议加「源文件记录数」），
    服务端见「失败」或「0 行而源文件记录数 > 0」即不完整。服务端同时把读回的 meta（`counts`、坏行、按表状态）随 facts 存下（现在被丢掉），判状态只看存下的这份。**这一项要 CC 桌面版读回结果加字段，归 cloud-stage2-3 / CC 桌面版那边定格式**；
    服务端先按「有字段照字段、没字段（旧版）按启发式」接：商品表 0 行而同一份结果里单位或仓库非空 → 当不完整，强制重读一次；
    重读后仍是 0 行且无状态字段 → 才当真空（新建的空账套也能用，不永久卡住）。
- 不完整 / 读取中时的行为：
  - 开始前判定（`_intake_precheck`）：这张票里还没定、需要靠账套认的行，**不出「新建」预选**，整张停在「账套资料读取中」（复用现有 hold READING
    的原因码与文案，不新增文案），同时发起一次重读（`masters.ensure`，在途不重复建）。读好了下一次判定按 C1 / C2 认。
  - 识别完那一刻（`line_items.prepare`）：照现状只存预选，不追加任何请求；LINE 出卡前追问也走同一判定，同样停在读取中而不问「新建」。
  - 对方档同理：facts 的客户 / 供应商表不可信时，提交不按票面新建对方档；写账侧现状已在读取中 hold。
- 人已经明确选了「新建」的行（`decided`）照人选的，不拦。
- 成本：不完整时多一次读账套（每本、每次不完整至多一次在途请求），不增加识别调用。

### 同步本身

- 第 2.3 节 #1、#2 是设计，不改；#3、#4 有现成自愈或兜底，等真机窗口结果，若副本里是 #3 且属测试副本暂停调度，不改代码。
- #6（非现用账套 facts 不刷新）：建议**可选**跟进：`prepare` 用到的 facts 超过 30 分钟（文件修改时间），照旧先用、后台 `ensure` 重读一次（同 Cowork `REREAD_AFTER`）。
  会增加读账套次数（每本在用的非现用账套最多 30 分钟一次，电脑读一本十几秒），默认不做，请主会话定。
- C3（非现用账套整套落 ERP）不做。利：ERP 档与对话账套完全一致。弊：年度账套 / 同期几本来回落，重演 11-13（一万多条逐条重写、档上名称在两本之间来回改）。
  C1 只按需认领单件、按码幂等，不来回改，已够解决本例。

## 4. 上下游与 Express / MR.ERP / 云端

- ERP 内：认领 / 补建的物料与落库建的同一形状，库存流水、单位、售价照 Express；之后现用账套落库按码认它（幂等）。现用账套里没有这件时，下一轮落库按
  「Express 里没有了」把它停用（`_retire`）——已用在单上的不受影响，下次再认会再启用。这是现有落库规则，接受。
- Express：写账载荷不变；行上有了 Express 码后照码写（比照名更准）。CC 桌面版不变，载荷版本不变。
- 云端账套与本地账套同一条路（同一种 facts、同一个 `target.pick`）。
- MR.ERP 公司：`book_of` 只对接 Express 的公司返回账套，MR.ERP 不进这条（主档整读全落，不缺）。

## 5. 隔离与权限

- 只取 `target.pick` 给出的那一本（本对话账套 / 按日期选出的那本），账套名单本身按公司税号 + 分店列；认领只在 `express_company = 本公司` 的档里找，
  补建的档归本公司。不碰别家公司的档（`masters.access.usable` 同口径）。
- 不新增接口、不新增前端调用；物料搜索（`own_products`）仍只列 ERP 物料。

## 6. 入口

- CC 直写 / 代录（电脑、手机网页同一服务端）、LINE 收单、网页上传识别、网页手工提交：都经 `line_memory` 或 `_intake_precheck`，一次覆盖。
- 相机、打印不涉及。

## 7. 共用件与连带回归

`python3 scripts/check-impact.py --files`（拟改文件）命中：erp.line.item-questions、erp.line.precheck-questions、erp.cc.masters、cc.operator.page、
cc.operator.start-card、erp.trade.line-stock、erp.entry.choices、erp.ocr、erp.execution、erp.tax-documents。按闸门逐入口实测记结果。
`express/masters.py` 只做抽函数（行为不变），落库回归用现有 `test_express_masters*` 守。

## 8. 存储与成本

- 不增加识别调用、不新增固定费用、不新增请电脑读账套的次数（只读已有的 facts 文件；没有 facts 就照旧，不为认档去读）。
- 每次判定多读一次本账套 facts（gz JSON，大账套约 1 MB，解析约 0.1–0.3 秒）；同一请求内按「账套键 + 文件修改时间」缓存一份索引，一次判定多张票只解析一次。
- 补建的 ERP 档每件一行，量 = 实际用到的存货 / 对方。

## 9. 删除、作废、追溯

- 补建的档带来源（`express_book`、`ledger`、`origin`），与落库建的无区别；单据作废不删主档（现有口径）。

## 10. 文案与官方 UI

- 不新增、不改任何界面文案；卡片只是少出「新建」那道题。

## 11. 测试与验收

- 单测（ERP `products/`、`express/`）：
  1. ERP 无此物料、本单账套 facts 有（按编码 / 条码 / 品名各一）→ 预选认出、补建一件带码物料、不出「新建」。
  2. 识别时 facts 没有，之后存了 facts → 开始前判定重认出（主档后到）。
  3. 账套也没有 → 仍出「新建」预选。
  4. 跨账套不串：同公司另一本账套 facts 有、本对话账套没有 → 不认；别家公司同码档不认领。
  5. 人已选（`decided`）的行、记忆命中的行不被覆盖。
  6. 品名在 facts 里几条都像 → 不认。
  7. 对方：ERP 无、facts 同税号唯一 → 认领 / 补建带码档；几条 → 照旧。
  8. 认领后现用账套落库幂等（不重复建、按码认它）。
- 流程（本机实验栈 maclab）：`erp.cc.operator.intake` 加一格「票上编码在本对话账套 facts 有、ERP 没有 → 开始前卡片不出新建、写入计划列出该存货」；
  电脑 + 手机视口各跑一遍；LINE 收单离线流程同一格。
- 没测到需真机的：云端 Express 真写（Z1 / TEST）、真机 CC 桌面版读回时序。列给真机窗口。

## 12. 要主会话定的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | 对方档（供应商 / 客户）是否一起做 C1 | 一起做：同一个模块、改两处提交认法，免得 ERP 先建一条按票面的档再挂码 | 不做也不会出错，只是多一条档、名称地址取票面 |
| 2 | 非现用账套 facts 30 分钟后台重读（2.3 #6） | 先不做；本次只用已有 facts | 账套里新加的存货在重读前认不出，退回「新建」（Express 侧仍照名对上） |
| 4 | C0 判据：CC 桌面版读回结果按表带读取状态与源文件记录数 | 由 cloud-stage2-3 / CC 桌面版定字段；服务端先兼容旧版（启发式 + 重读一次再认空） | 只有启发式时，新建的空账套第一次会多等一轮重读 |
| 3 | `operator.py` 加一行 `refresh` 调用：与 local_bfb95212 同文件不同函数 | 我只动 `_intake_precheck` 开头一行；他们先合入的话我变基 | 无 |

## 13. 工作量与排期（机器耗时）

1. 服务端：`book_match`（状态 + 四类认领）+ `masters` 抽函数与存 meta + 各接入点 + C0 停在读取中：写代码约 2.5 小时。
2. 单测约 1 小时；全闸门约 25 分钟；候选离线约 30 分钟；流程（maclab，电脑 + 手机）约 40 分钟；code-review medium 约 15 分钟。
3. 合计约 5.5 小时；不需要用户动手。CC 桌面版按表带读取状态（C0 判据字段）另算约 1 小时 + 发版，归属由主会话定（与 cloud-stage2-3 查的 0 条原因相关）。真机验证另排。

## 14. 主会话审定（11-30）与施工口径

审定：客户 / 供应商、仓库一起做；MR.ERP 一起做（同一入口，状态取公司同步状态）；**不做服务端启发式**（用户口径：不拆东墙补西墙）；
不加定时重读，只保证按需读覆盖非现用账套；`operator.py` 只动 `_intake_precheck` / `intake_own_view`，不碰并行窗口的函数。
多于一个候选（品名几条都像、同税号几条）照现有选项交人选，不自动挑。

施工后的实际口径（以代码为准，`express/book_match.py`）：

- **可信**：资料存在、没有在途的读请求、最近一次读没失败。CC 桌面版新版（cloud-stage2-3 的 bb3e35674）缺商品 / 客户 / 供应商表回失败码
  `account_tables_missing`，不再 done + 0 条；meta 带 `folder` / `rows`。服务端 `_land` 把 meta（`folder` / `rows` / `counts` / `bad_rows`）
  随资料存在 `read_meta`。旧版桌面版（meta 无 `rows`）照现状当可信，不猜。
- **不可信时**（在读、读好没取、读失败、没读过）：开始前判定整张停在 `express.masters_reading`（卡片「等待」，既有原因码与文案「正在读取 Express 账套」），
  不出「新建」题，并按需发起读取（`masters.ensure`，同一份账套同时只一件；没有电脑能读不建）。
- **按需重读（第 2.3 节缺口⑥）**：查实「读回一律刷新资料」——`_land` 在判现用账套之前先 `facts.save`，非现用账套也刷新；缺的是准备写账只在资料
  不存在时才请读。现在：有认不出的行、且资料存下超过 10 分钟（`FRESH`）→ 按需重读一次，读回成功仍没有才交回「新建」。只在用户开始写入时触发，不加定时任务。
- **MR.ERP**：没有资料文件；公司同步状态为排队 / 读取中 / 落库中时，有认不出的行 → 卡片「等待」，原因码 `collection.mrerp_reading`（既有，四语「正在读取 MR.ERP」）。
- **各入口**：CC 直写 / 代录（开始前判定现算 + 识别完预选）、LINE 收单（识别完预选按账套认；出卡前追问的「新物料」题仍在识别那一刻定，见限制）、
  网页上传识别与提交补选（按账套认）、提交时对方档（按账套认领）、写账取仓码（6 处统一 `book_match.warehouse_code`）。
- **限制**：LINE 收单在识别完立即追问物料，那一刻账套资料不可信时照旧问（LINE 没有「等读回」的状态，加了要新流程）；网页表单同理，人在页面上可改。

## 15. 11-30 真机核对后的补充（主会话转来的副本事实）

副本事实：Z1（CO-212692）挂 5 本账套；`target.current(Z1, 今天)` = 云端 DAT（空模板，7c6106b8）；对话选中的是云端 TEST（8ee4cccf），
TEST 的资料里有 05-ACER-52X，ERP Product 里没有；那次读主档请求 043292c5 读的是 DAT。

1. **为什么读的是 DAT**【证实·代码】请求 `express_masters` 的路分两类：
   - 写账准备 / 收款 / `book_match` 走 `masters.ensure(company, book)`，book = `target.pick(公司, 单据日期, 本对话账套)`（对话里 = TEST）；
   - 公司自动同步（queue / advance / kick / check_soon、公司页手动、选择框和主档列表的「用时再核」`live.touch`）走 `masters._request`，一律按 `target.current` 读（= DAT）。
   【推断·时序】043292c5 由后一类发出；对话判定与写入本来就用 TEST 的资料，认不出的直接原因是行物料只查 ERP（ERP 只有现用账套落库的档）。本分支 C1 / C2 已修。
2. **现用账套为何是 DAT**【证实·代码】今天没有任何一本覆盖今天，`target.current` 走兜底「期间最晚的那本」；DAT 与 TEST 同为 2021 并列，`max` 取名单在前的 DAT。
   对话改选账套只写对话自己的账套（`assistant.ledger`），不写 `choices.ACCOUNT_SET`、不改现用账套。
   - 主会话定：把 10-17「同期两份按公司按年度问一次、记住」贯彻到兜底分支。已改：`target.masters_choice` / `target.current` 在并列时同样问一次、按同一个 ACCOUNT_SET 记住；没选前 `current` 回空，自动同步停在现有「同期几份要选」状态，不落库、不停用；只有一本最晚的照旧。
   - 停用范围（自动同步只停用来源于同一本账套的档）：档上的 `express_book` 记的是账套名称、只在新建时记一次，不能当来源账套用（同名账套分不开；跨年度会让新年度删掉的档永远停不掉）。方案 A / B / C 已报主会话，定之前不改停用。
3. **收款选客户为空**【证实·代码】`collection.service.customers` 只搜 ERP 里本公司的账本客户，Z1 只有 DAT 落库的（空）。已纳入同一入口：
   客户搜索、核编号、取名称都按收款写进的那本账套（本对话账套；网页 / LINE 按今天）已读回的客户表；那本没读过、MR.ERP 公司照旧查 ERP。
4. **流程格**：`erp.cc.operator.intake.other-book`（同期两本、对话选的不是现用那本：按对话那本认出、不提新建，写入计划目标是对话那本；写入按本对话账套推另有 `erp.cc.conversation-ledger`）；
   `erp.company.masters.latest-tie`（最晚期间并列：同步停下、公司页选一次、记住后同步读与按期间日期写单都用所选那本）。都跑电脑 + 手机。

## 16. 停用范围（主会话 11-30 定 A）与部署注意

- ERP 商品 / 客户 / 供应商各加一列 `express_claimed_from`（Data，只读隐藏，沿用 `express_book` 的标题，不新增界面文案；在 `express.locks` 里同样锁住）。
  只有写入前按对话账套认领（`masters.claim`）时写入那本账套的键；落库按码认到就清空；自动同步停用时跳过「认领自别的账套」的档（`masters._retirable`）。
  同步来的档字段为空，跨年度停用口径不变。单测：`express/test_book_match.py` 的 `RetireScope`。
- **部署注意**：三个 DocType 加列，部署走 `bench migrate`（`deploy.sh` 照常）。迁移前后各核一次三张表有没有 `express_claimed_from` 列
  （`DESCRIBE \`tabERP Product\`` 等，或 `frappe.get_meta(...).has_field`）。新列空值即可，不用回填补丁。
  落库查询（`masters._mine`）会读这一列：**先迁移再起新代码的后台进程**，否则主档同步在迁移完成前会报缺列。
- **部署注意（12-01 变基时补，主会话要求核实）：硬拦 `push._conversation_lost` 不会拦住线上的代录交单。**
  硬拦只在「带了 `operator`（代录交单）或此刻在 CC 对话工具里」且解析不出这家的本对话账套时停下。逐个列出进 `push.send` 的调用方
  （行号以 `pearnly/masters-match-at-write` 变基后为准）：

  | 调用方 | 进 `push.send` 时 | 结论 |
  | --- | --- | --- |
  | 代录交单唯一出口 `express/operator.py:879` `submit` → `push.send(operator={**batch,…})` | 带 `batch["task"]` | 见下面三条来源 |
  | ① 写入计划「写入」`pearnly_core/assistant/write_plan.py:322` → `express_operator/api.py:289` `hand_in` → `:235` `start`（批次 `:274-277` 带 `task`） | 带 task | 代录模式只在会话有 `operator_task` 时成立（`write_plan.py:196-200`），task 不会空 |
  | ② 引导菜单开始 `pearnly_core/assistant/guide/documents.py:514` → `hand_in(plan["operator_task"])` | 带 task | 同上，计划的 `operator_task` 来自会话 |
  | ③ 任务内重交 `express_operator/tasks.py:463` `_resubmit`（批次 `:468` `"task": doc.name`；调用方 `rehand :519`、`answer :539/546`、`:348`、`:565/569`、等电脑叫醒 `:625`） | 带 task，且在 `guided.within(doc.session_id)` 里 | 带 task |
  | `api.start` 本身 | 不是网页接口（`api.py:237` 注明测试锁住不 whitelist） | 只经 ①② |
  | 网页「再写一次」`express/api.py:444/458`、提交后排的后台件 / 每分钟巡检 `push.py:145`、`:1063`、CC 直写出口 `cc_tools.py:311`、`api.py:369` | 不带 operator | 不在对话里不受硬拦（对话里的直写本来就该按对话账套，带会话） |
  | MR.ERP 的单 | `_send` 开头按 `ledger_target` 转 `mrerp_push.send` | 不经硬拦 |
  | Cowork 代录 `pearnly_cowork/assistant/operator_source.py:482` | Cowork 自己的写账，不调 ERP `push` | 不受影响 |
  | LINE、定时任务 | 不走代录交单 | 不受影响 |

  有 task 时按任务认会话：`tasks.create`（`express_operator/tasks.py:201`）同一事务建会话（`sessions.open_operator`），旧任务有补建会话的补丁；
  只有站点没配 CC 引擎时不建会话——这种站点没有 CC 对话，写入计划进不去，交单的 ①② 都到不了，③ 只重交已交过的任务（也就不存在）。
  任务的会话挂的就是任务的公司（`open_operator` 写 `project = task.company`），所以「会话挂别家」在线上不会出现；解析不出账套时按设计停在
  「本对话账套未定」（这是要的管钱底线，不是误伤）。流程里三条直接 `push.send(operator=…)` 不带 task 的造数据（dialog-choice、
  stop-choice、blocked-answered-once）已改成先建代录会话、交单带 task，同线上。
- **存量写账件**：部署前已排进写账队列的代录件（`Pearnly CC Job`）由电脑领走执行、回执走 `push.job_changed`，不再进 `push.send`，硬拦碰不到；
  转人工后要再交的，走 ③（批次带任务号）或网页「再写一次」（不带 operator，不受硬拦）。代录批次里的任务号不落在单据或写账件字段上，
  每次交单现从任务取（`_resubmit` 现组批次），没有「存量任务号为空」的数据要迁移。部署前还在「等电脑」的任务部署后被叫醒（`:625`），
  同样带任务号。**不需要迁移或兼容补丁。**
- 产品地图：本分支改到 LINE 入口文件（`erp.line.postback.erp_item`，只能真机），`check-product-map` 在补真机记录前是红的（预期），
  真机由主会话排（步骤单 `~/pearnly-devtools/handoff-1130/主档认领-LINE真机步骤.md`），记录写回本文件第 17 节。

## 17. 真机记录

真机记录 | erp.line.postback.erp_item | 2026-12-01 | 4b16a5f51 | 三星 + 测试官方号 + testerp 副本（测试机1） | 通过 | 票 A 识别完不问新物料、卡片标入库、认领 CCBK-1130（claimed_from=be4d2124）；票 B 照旧问新物料

- 被测源码：集成分支 `pearnly/train-1201` 的 4b16a5f51（= 手机表格 e6104c2de + 本分支变基后 21 个提交），挂测试机1、外部回读确认；
  合入头多出的 e12929446 只改测试工具（流程浏览器时区），产品代码与被测相同。
- 公司 CO-140489（现用账套 69EXP\TEST，key be4d2124…，期间 2026）；没用 Z1：副本里云端连接移除后 Z1 的 `target.pick` 回 account_set_missing。
  票 A：认领出 PRD-212822（express_company=CO-140489、express_claimed_from=be4d2124…、origin=express），编辑页物料「สมุดทดสอบ CCBK 1130」、入库勾选；
  票 B：照旧出「全部新建并入库 / 全部只记账 / 逐项选择」。两票已取消（LI-212821、LI-212823），PRD-212822 已停用，资料里的 CCBK-1130 已删。付费识别 2 张。
- 证据：`~/pearnly-devtools/handoff-1130/主档认领-LINE真机/`（截图 1–6、控制台与清理回读）。

## 18. 验证（分支头见提交说明；生产镜像 4b5dec8b、本机实验栈 pearnly-mmatch-lab）

- 单测：`express/test_book_match.py` 48 个；受影响旧测试在生产镜像里重跑通过（代录收单 23、LINE 收单 155、CC 收单 16、写账直连 237、
  写账判定 34、收款 113 + 80 + 46 + 28、MR.ERP 60 + 47 + 21、公司 46、本对话账套 30 等）。
- 候选离线：`cand-local.sh offline` LANE EXIT 0（118 组）。
- 流程（电脑 + 手机，实验栈挂本分支）：r1 / r2 / r3 合计——
  `erp.cc.operator.intake`、`.sales`、`.new-item`、`.book-item`（新）、`.other-book`（新）、`erp.company.masters.latest-tie`（新）、
  `erp.company.masters.same-period`、`erp.cc.conversation-ledger`、`erp.cc.guide.collection`、`.offset`、`erp.cc.typed-collection`、
  `erp.web.collection`、`erp.line.collection`、`erp.collection.date`、`erp.collections.refused`、`cc.operator`、`cc.sidebar-modes` 全部通过。
  r1 里收款引导两格不通过，原因是流程造的客户只在 ERP、不在账套客户表（与真实不符），已改 `collection_lib` 造数据，r2 通过；
  other-book 第一次是流程没取计划的账套字段，已补，r2 通过。
- 代码审查（code-review medium）：发现 5、真问题 5、修了 5（在读同步挡住认得出的行、等待前没写回、流程种子缺单位、认领锁超时抛错、读失败频繁重发）。

### 12-01 变基到 main 795053f2f 与集成分支 pearnly/train-1201

- 变基冲突只有 A1+B 两处（流程 `prepare` 合成 `book_item` + `one_group`；登记表按 id 两边都留）；补单测钉住叠加行为（代录交单只标排队 →
  紧接着按任务会话账套准备、并列不问；拿不到 → 本对话账套未定），`tests/test_cc_conversation_ledger_erp.py` 35 个通过。
- GitHub Flows 抓到三条流程（dialog-choice、stop-choice、blocked-answered-once）直接 `push.send(operator=…)` 不带任务号，被硬拦停下；
  改流程先建代录会话、交单带任务号（线上调用方都带，见第 16 节），不放松硬拦。
- 本机实验栈（生产镜像 4b5dec8b）：本分支 23 条 44/44、修正后 3 条 3/3、其余代录族 13 条 28/28；train 上两边代表 16 条 28/28；
  流程浏览器时区固定曼谷后，按 UTC 机器跑 cc.operator / cowork.operator.unknown / cowork.pending.operator 10/10。
- 全闸门只红产品地图（真机记录补上后转绿）；候选离线 LANE EXIT 0；code-review medium 发现 2、修 2（单测覆盖）；逐提交公开扫描拦截 0。

### 影响清单逐入口（`scripts/check-impact.py`）

| 入口 | 结果 |
| --- | --- |
| erp.line.item-questions | 没测到（只能真机：LINE 官方号 + 付费识别；步骤单已写，主会话排 12-01 真机）；离线 LINE 收单 155 个通过 |
| erp.line.precheck-questions | 没测到（同上，真机）；离线 test_write_precheck_line_ask 39 个通过 |
| erp.cc.connect | 通过（离线 test_erp_cc_companies；连接本身未改） |
| erp.cc.write | 通过（流程 erp.cc.conversation-ledger、代录放票 5 条；离线写账直连 237）；真写 Express 没测到（要测试机） |
| erp.cc.masters | 通过（流程 same-period、latest-tie；单测 RetireScope / LatestTie）；真电脑读回没测到 |
| erp.cc.stock-void | 通过（离线写账直连）；真写没测到 |
| cc.operator.page | 通过（流程 cc.operator 电脑 + 手机、新旧数据） |
| erp.mrerp.direct | 通过（离线 60） |
| erp.collection.server | 通过（离线 113 + 流程收款 6 条） |
| erp.cc.stock-entry | 通过（离线写账直连、库存四单引导 27）；真写没测到 |
| erp.cc.pos-day | 通过（离线写账直连）；真写没测到 |
| erp.cc.pos-refund | 通过（离线写账直连）；真写没测到 |
| erp.trade.line-stock | 通过（离线 test_erp_line_item_choice 17）；网页手点没测到（没有对应流程） |
| erp.cc.collection | 通过（流程 erp.cc.typed-collection、erp.cc.guide.collection 电脑 + 手机） |
| erp.mrerp.masters | 通过（离线 test_erp_mrerp_onboarding 21） |
| cc.operator.start-card | 通过（流程代录放票 5 条） |
| erp.entry.choices | 没测到（网页选择框未改；提交时按码认的路径由离线写账直连覆盖） |
| erp.ocr / erp.execution / erp.tax-documents | 没测到（付费识别）；识别后预选的改动由单测与流程造的识别结果覆盖 |
| erp.cc.stock-transfer | 通过（离线写账直连）；真写没测到 |
| shared.conflict-catch | 通过（闸门内冲突类检查与测试） |
