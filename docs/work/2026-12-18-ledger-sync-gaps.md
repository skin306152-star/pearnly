# 账套同步缺口（12-18）：评估

分支 `pearnly/ledger-sync-gaps-1218`，基线 origin/main `c5e79c63f`。本文件先是评估（待主会话审），审定后续写施工记录。
按 `docs/development/templates/impact-assessment.md` 各项写在每件之内；没有用户可见文案改动，不涉及 Frappe 新页面。

## 一、Express 依赖的数据变动有没有漏同步

完整的「19 类数据 × CC 是否上报 × ERP / Cowork 是否更新 × 多久生效」表与证据链在共享笔记 `勘察-Express数据依赖同步-1218.md`（行号对 `c5e79c63f`，主会话自取）。这里只列结论与真漏的。

### ISINFO 默认科目：确定结论

ISINFO 一变，CC 盯守马上报，两边都会重读；**但写账用的 6 个默认科目两边都不是重读的那份，而是 CC「扫描账套名单」时带的 `mapping`**，最长要 24 小时才换新：
- ERP：重读后的资料里已是新科目，但 `express/prepare.py:34` `{**facts.mapping(data), **book.get("mapping")}` 让账套行（扫描名单）那份盖掉它（已核）。
- Cowork：重读的主档快照不带默认科目，用的也是扫描名单那份。
- 扫描名单只在登记表 / 所选账套科目表变、每 24 小时、CC 重启或点「重新读取」时重跑；写单前不再现查这 6 个科目。旧科目一般仍能记账，于是照旧写进旧科目。
- ISINFO 里产品读的其它设置（现金科目等）ERP 重读当场更新。

### 真漏的（产品在用、变了却不更新）

| # | 漏洞 | 证据 | 修法 | 工作量 | CC 桌面版 |
|---|---|---|---|---|---|
| 1 | ISINFO 默认科目改了最长 24 小时才生效 | 见上 | CC 盯守发现 ISINFO 变 → 触发一次重扫，下一拍心跳把新 `mapping` 报给两边（接进现有盯守，不另起）；ERP 同时把 `prepare._config` 改成重读资料优先、账套行兜底，不等 CC 发版先生效 | CC 1–2h，ERP 0.5–1h | 是（随 1.12.28；Cowork 只能靠这步） |
| 2 | ERP 只刷新「现用账套」，跨年 / 上期 / 对话里选的往年账套一直用第一次读回的资料，无时限 | 盯守、10 分钟标记、每小时兜底、写后重读都只对现用账套（详表第 2 节） | ERP 盯守名单照 Cowork 口径扩到 30 天内读过的账套：非现用账套变了只重读存资料，不落库 | 2–3h | 否 |
| 3 | 客户的服务品销项税历史（`srv`）永远到不了服务端 | CC 报了（`companion/.../express_masters.py:243`、`catalog_probe.py:186`）；服务端净化 `cc_desktop/wire/report_rules.py:91` `CUSTOMER_KEYS` 没有 `srv`（ERP `express/facts.py:116`、Cowork `connections/reports.py:352` 都走它）→ `express_rules/push/choices.py:850` 销项判定一直拿不到历史。已核，远端分支里也没人加 | `CUSTOMER_KEYS` 加 `srv`；补一条走净化层的测试 + 契约测试（同 SUPPLIER_KEYS 那条） | 0.5–1h | 否 |
| 4（低） | Cowork 丢掉的应收 / 库存类变动里有它在用的：供应商税口径（来自进货单表）、部门用量、用过的仓 | 详表第 4 节 | 这几类变动只记标记、下次用到时补读；或至少改对 `connections/ledger_watch.py` 文件头的说明 | 约 1h | 否 |

按设计的延迟、不算漏：单据簿 ISRUN 有意不盯（ERP 随下一次录单或 24 小时兜底读到，写单编号由 CC 写时现取）；Cowork 科目历史 1 天重读。

### 建议

1、2、3 做；4 只改说明（收益小，补读兜底已在）。3 是确定的缺陷，最小、先做。1 的 CC 部分随 1.12.28。
与 small-fixes-1218 不交叠；3 与收款日期 / 服务税口径线（collection-date）同属服务税口径，只动共用净化字段，合入前对一次。

## 二、ERP / CC 通道认账套少一档（网络路径 + 内容键）

### 真实证据

- ERP / CC 通道：`apps/pearnly_core/pearnly_core/cc_desktop/contracts.py:137` `book_identity(path, uid)` = 有文件号用 `uid:…`，没有就 `path:<本机写法>`；
  `book_key` = 它的哈希（`contracts.py:142`）。认定是**无状态**的：每台电脑各自算键，同一个键就是同一本（`books.py` `_book` 合并）。
- Cowork：`express_rules/targets/identity.py` `resolve` 是**有状态**的登记（文件号 → 网络路径 + 内容键 → 本机写法 → 待认定 7 天），
  靠 `Cowork Express Account Set` 登记表把不同写法认成同一份。
- CC 桌面版 1.7.0 起每行账套都报 `uid` 与 `share`（`companion/src/companion/account_probe.py:343-355`），1.12.27 也是。所以对现行 CC，
  ERP 只有「文件号取不到」时才退回路径；没有文件号的电脑多半是 1.7 前的旧版，那时 `share` 也没有，加网络路径档对它无效。
- 12-18 测试机 2 实测（small-fixes-1218）：`P:\69EXP`、`\\<ACCSRV>\ACCOUNT\69EXP`、`\\<ACCSRV>\d$\ACCOUNT\69EXP` 三种写法**文件号相同**，第 ① 档已能认成一本。
  而且 `P:` 换算出来的网络路径是 `\\<ACCSRV>\ACCOUNT\…`（命名共享），`d$` 那条是 `\\<ACCSRV>\d$\ACCOUNT\…`（管理共享），**两个网络路径字符串不同**——
  加了网络路径档也合不了这一对；能合的只有「同一个共享的盘符写法 vs UNC 写法、且文件号取不到」。
- 混合情况（一台有文件号、一台没有）无状态认定合不了：一台算 `uid:…`、另一台算 `share:…`，仍是两本。要合就得照 Cowork 引入登记表，那是重做 ERP 通道。

### 建议

**先看生产计数（第四件 b）再定，倾向不改认定规则**：
- 若线上「没有文件号的账套行」为 0 或只在 1.7 前的旧电脑上 → 不做，只在 `contracts.book_identity` 定义处写明「为什么没有网络路径档」，结束这条登记。
- 若线上确有「新版 CC、文件号取不到、但有网络路径」的行 → 做最小一档：`share:<规整网络路径>|<内容键>`（内容键 = 税号 + 分店 + 期初，备份副本放到同一处也要内容一致才认，放到别处网络路径不同不会认）。

若要做，迁移与兼容（写在这里供审）：
- `Pearnly CC Book` 没存 `share`，**原生 patch 算不出新键**；只能在下一次心跳 `books.replace` 时换键。做法：replace 里对「同一台电脑、同一路径、旧键是 `path:` 新键是 `share:`」的行登记旧键 → 新键，
  同一事务内把按 book_key 存的引用改过去（`ERP Express Choice` 账套记忆、未完成的 `Pearnly CC Job` / `Pearnly CC Request`、`ERP Collection`、`ERP Receivable Snapshot`（有唯一约束，先查冲突）、live 盯守行），幂等（新键已存在就跳过）。
- 旧版 CC 1.12.27 连新服务端：它报 `uid` 与 `share`，有文件号时键不变（`uid:` 档优先），行为与今天相同；只有文件号取不到的行换键一次。1.7 前的旧版不报 `share`，键不变。
- 回退：换键是数据迁移，回退旧服务端后旧服务端会按 `path:` 重新算键，replace 把 `share:` 行删掉重建 → 记忆再丢一次。所以回退前要反向映射；这是不做的另一个理由。
- 工作量：做的话约 1 天（含迁移与测试）；不做 0.5h（定义处说明）。共用件 `cc_desktop`，连带 ERP 全部选账套入口。
- 与 small-fixes-1218 交叠：`express/target`、`choices` 账套记忆、`books.py`。若做，需排在它之后。
- CC 桌面版：不用改。

## 三、作废的无文件号旧登记并排显示成「同名两本」

### 真实证据

- Cowork：`connections/pool.py:350` `listing` 把可达行 `state in (ok, stale)` 的登记全部列进池目录，不看报到时间；
  1.7 前旧电脑登记的那本没有文件号，新电脑报的同一份先进待认定（`pending_identity`，不进目录），旧电脑 7 天不报后待认定退出、新登记一本（`pool.py:46` `PENDING_EXIT`）→ 两本同名并列。
  旧电脑行的 `seen_at` 由心跳 `touch` 每天补记（`pool.py:751`），不报了就停在最后一天。
- ERP：`cc_desktop/books.py` `for_company` 按 book_key 分组列出，不看电脑在不在线；旧电脑（路径键）与新电脑（文件号键）各一本。电脑行 `Pearnly CC Device.last_seen_at` 是报到时间（`devices.py:195`）；`CC Book.seen_at` 只在行变时写，不能用。
- 两边都只有「报旧写法的电脑不再上报、但没从团队删掉」才出现；电脑一删，`books.drop_device` / `pool.forget_device` 就把行删了。

### 建议：做，按草案判据

列出时不显示同时满足以下的那本：① 报过它的电脑**全部**超过 7 天没报到；② 同一连接（Cowork）/ 同一税号 + 分店（ERP）里**另有一本内容键相同**、且有 7 天内报到的电脑够得到。
不改认定规则、不删任何行；旧电脑一回来（报到时间刷新）那本自动重新出现。

- Cowork 落点：`pool.listing`（池目录唯一出口，目录、选项、归属都从它来）。内容键用登记上的 `content_key`；报到时间用可达行 `seen_at`。
- ERP 落点：`books.for_company`（10 处调用全走它）；`find(key)` 不藏（记忆按键回查时照实给出，由调用方判可不可写）。内容键在 ERP 侧按 税号 + 分店 + 期初 现算（与 Cowork `content_key` 同一口径，取 `identity.content_key`）。
- 只在「另有在线同内容」时藏，所以**不会把一家公司唯一的账套藏掉**；旧电脑本来也派不了写入（离线），藏起不减少能写的账套。

记住选过旧那本的地方会怎样：
- ERP：按公司 × 年度记的账套选择（`express/target.pick`）——旧键不在名单里，候选只剩新那本时直接用它，不再问；候选仍有多本时按「没选过」再问一次。
  对话里已选定的旧键（`named`）→ 回「那本没连接」（`NO_BOOK` + `missing`），用户重选。都是现有路径，不加新状态。
- Cowork：票上已存的 `push_account_set` 是旧键 → 冻结目标时报 `erp.account_set_unavailable`（与电脑被删时同一路径，`targets/freeze.py`），用户在现有入口改选；按账套存的选择记忆（`Cowork Express Choice.account_set`）留着不删，新那本没有记忆的会照常问一次。
- 工作量：Cowork 1h + ERP 1h + 测试 1.5h ≈ 3.5h；共用件 `cc_desktop/books.py`、`connections/pool.py`，按连带回归闸门跑选账套各入口。
- 与 small-fixes-1218 交叠：`books.for_company` 是它「同期多本先问账套」读的名单；我只加过滤，不改签名与返回形状。**动 `books.py` 前请主会话排先后。**
- CC 桌面版：不用改。

## 四、生产只读核对

脚本与说明：`~/pearnly-devtools/prod-ro-1218-ledger/`（`ledger_ro.py`、`run.sh`），本机用桩跑通；未连生产。

- 一次 SSH，两个 web 容器（erp / cowork）各跑一遍，遍历该容器全部站点；每站 `SET SESSION TRANSACTION READ ONLY`，只 SELECT / SHOW，结束 rollback。不进数据库容器；容器与主机上的临时脚本跑完即删。
- 输出只有计数、键的哈希前 8 位、日期；039 / 048 / 050 部分另输出冰类商品的品名 / 编码 / 记住的值（不含公司名、路径、账号、税号）。站点名只留在本机原始输出，共享笔记里用哈希。

| 项 | 查什么 | 表 |
|---|---|---|
| a 同名两本 | ERP：同税号 + 分店 + 期初、键不同，某本电脑全 7 天未报到、另一本有在线电脑；Cowork：笔记里那条 SQL（内容键相同、旧本可达行全 7 天未报到、另一本 7 天内报到）；以及这些旧本被选择记忆引用的条数 | `Pearnly CC Book` + `Pearnly CC Device`；`Cowork Express Account Set` + `Cowork Express Reach` + `Cowork Express Choice` |
| b 路径退回 | ERP 没有文件号的账套行数 / 本数 / 电脑数、这些电脑的 CC 版本与最后报到、被 Job / Request / 收款 / 应收快照 / 账套记忆引用的条数；Cowork 可达行「只有网络路径没文件号」与「两样都没有」的行数 | 同上 + `Pearnly CC Job`、`Pearnly CC Request`、`ERP Collection`、`ERP Receivable Snapshot`、`ERP Express Choice` |
| c 039/048/050 | 见下 | `Cowork Express Choice`、`Cowork Express Choice Change`、`Cowork Express Account Facts` |

039 / 048 / 050 指什么（出处 `main-handoff-2026-12-15.md` 第 33、78 行）：12-15 晚会计在线上对 69 号那本销售账套的三张销售票（IV69/11-039、048、050）手选商品，
被「此账套记一次」记住：039「冰块」→ 选了 004 号冰块商品；048、050 是两个错字品名（多一个「หลอด」、050 还少了声调符），应该对到「大管冰」；050 的框曾预填「新建」。
要核的是：① 这三条商品记忆实际记成了什么（值是已有商品编码，还是「新建」）；② 记忆改动历史；③ 那本账套最新读到的商品主档里有没有多出错字名的商品（若 050 选了「新建」且已推送，Express 里会多一个错字商品）。
查法：商品记忆 `kind='item'` 且主题含冰类字样（这三条的品名都含同一段），取主题末段（品名）、值、标签、时间；再取同一本账套的主档快照里含该字样的商品。

## 五、交叠与 CC 桌面版

- 与 small-fixes-1218：第二件（若做）与第三件 ERP 部分都在 `cc_desktop/books.py` / 账套记忆附近；第三件只在 `for_company` 末尾加过滤，第二件改 `book_identity` 与 `replace`。请主会话排先后。
- CC 桌面版：只有第一件漏洞 1（ISINFO 变触发重扫）要改，随 1.12.28；其余都不动。

## 六、合计工作量（审定后）

第一件 1+2+3 约 4–6h 写 + 机器（闸门、候选、CC 整套、流程）约 2.5h；第三件约 3.5h；第二件视生产计数，倾向不做（0.5h 写说明）。生产只读一次约 10 分钟。

## 七、审定与施工记录（12-18）

主会话审定：第一件漏洞 1、2、3 做，4 只改说明；第三件做；第二件等生产计数。生产只读由主会话 15:11 亲自跑一次（13 站，全部只读、无错）。

生产结论（计数，脱敏样例在共享笔记「生产只读-账套同步缺口-1218.md」）：
- 第二件：ERP 账套行没有一行缺文件号，Cowork 可达行全带文件号 → **关闭**，定义处写明原因。
- 第三件：ERP 0 处；Cowork 1 处（旧本 10-18 后没报到，没有选择记忆指着它）。上线后回读确认不再并排。
- 039 / 048 / 050：三条记忆都指向已有商品（不是新建），没有改动历史；最新主档快照里没有错字商品。

| 提交 | 内容 | 检查 |
|---|---|---|
| 6973a8b86 | 客户档 srv 不再被净化掉；历史一贯一种的账套照历史写（一贯 2 原来静默写 1） | 契约 163、引导判定 69、相关 22 个测试文件 |
| d52de9e2c | ERP 6 个默认科目取读回资料与扫描名单里较新的那份 | ERP 直写 253 |
| 4ae0f6cc1 | Cowork 池目录藏作废旧登记 | 池 89、目录相关 6 个测试文件 |
| c307306a7 | 两处说明（Cowork 盯守文件头、ERP book_identity） | — |
| 4034dd7f7 | CC 桌面版：ISINFO 变触发一次名单重扫（15 分钟内最多一次） | test_ledger_watch 13 |

srv 前后对比与各入口清单：共享笔记「srv前后对比-1218.md」。主会话定：一贯 2 改正、引导入口问一次都同意；非引导入口是否补问待定。

待做：第一件漏洞 2（ERP 盯守按「有读回资料、仍有电脑报着的账套」，不设时限，主会话已同意）与第三件 ERP 侧 `books.for_company` 过滤，等 small-fixes-1218 第四项合入后变基再做。
