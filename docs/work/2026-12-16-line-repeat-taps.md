# LINE 连点只回一次、菜单不再多等一次问语言（12-16）

分支 `pearnly/line-repeat-taps-55bf40`，基线 main `6ffa02b4d`。三个产品共用的 LINE 层（`pearnly_core`）一次改，产品处理器不动。

## 起因

真实客户在 ERP 官方号富菜单「收款」上 4.3 秒点了三下（间隔 2.1 / 2.2 秒），回了三遍「选账套」；卡上「取消」0.8 秒双击回了两遍。
线上数据（主会话只读拉取，只留本机）：点下到事件投到我们 1.6–1.7 秒；第一下处理 1.74 秒，第三下 0.60 秒。

## 1. 连点只处理一次（`line_lane/lane.py`「同一指令连点」一节）

- 在道里、处理器之前判：这条是**按钮**（postback 数据 + 日期选择的值）或**打的一句字**，与本人**上一条处理过的**事件同一指令，
  且**点下时刻**（LINE timestamp）早于上一条处理完 + 3 秒 → 事件记 `ignored`（detail `repeat`），不回话、不重开流程；用量记 `lane_repeat`。
- 为什么这样判：比点下时刻而不是到达时刻，LINE 投递慢、在道里排队都不会把隔很久的再点误判；只比「上一条」，A、B、A 时第二个 A
  照常处理；被丢掉的不更新「上一条」，三连点按第一下算。余量 3 秒：12-16 第三下在回复发出后约 0.9 秒点下，回复上手机、人看清要时间；
  看过回复再点（翻页、【查看结果】、隔 20 秒再点）照常。
- 按 12-16 实况代入：第 2、3 下（33.011 / 35.182）早于 34.353 + 3 → 丢；22 秒后那下照常；取消双击第 2 下丢，隔一段再点照 11-19 回状态。
- 不变的：LINE 重投（同 webhookEventId）照旧在收件时挡；确认卡「บันทึก」的一次性确认号、行锁、参考号查重照旧（处理器没动）；
  图片 / 文件 / 贴图每条都收下、并打断连点；道的顺序、租约与串行锁不变（丢弃发生在已认领之后、同一轮里）。标记放 Redis，只存指令摘要与完成时刻；
  Redis 不在就不判。

- 翻页按钮原来每页数据一样（ERP 收单「还有 N 张」【继续】`a=erp_item&v=more`、DMS「还有结果」【查看结果】`action=show_result&k=…`），
  看到新一页 3 秒内再点会被当连点。改为带上还剩几条（`&n=…`），每页数据不同；处理器只读 `v` / `k`，旧卡上的按钮照常。
  DMS「还在录入」那个【查看结果】不变：3 秒内重点仍算连点（结果没好，回的也是同一句）。
- 判定比的是 LINE 的点下时刻与本机处理完时刻，两边时钟都按 NTP 走；偏差会加减到 3 秒余量上（审查记录，未改）。

## 2. 按钮一到就发 loading：实测后不做，维持 0.6 秒计时

0.6 秒计时的原意是「秒回的不闪三个点」（10-24）。实验栈实测（LINE 来回按线上反推 0.55 秒）：三个点自己要一个来回才显示，
回复又必须等它落地（否则三个点出现在回复之后、挂满秒数），一到就发时秒回的菜单从 **0.58 秒变 1.11 秒**，三个点也不比原来的回复早。
所以按钮仍走计时；处理真慢（过 0.6 秒）时照旧出三个点。点菜单那次慢的真正原因见第 3 条。代码里在计时器那段写明了这个结论。

## 3. 点「收款」为什么 1.7 秒

本机实验栈计时（`scripts/line-collection-start-lab-timing.py`，走真实的道 → ERP 处理器 → `line_collection.start`，LINE 出站换成按
0.55 秒回应的替身，每格 5 遍中位数）：

| 情况 | 改前 | 改后 |
|---|---|---|
| 处理器本身（LINE 不计时） | — | 0.03 秒 |
| 语言缓存一小时过了（冷） | 1.14 秒（问 LINE profile 0.55） | 0.58 秒（不问） |
| 语言缓存在（热） | 0.58 秒 | 0.58 秒 |

线上冷点击 1.74 秒 = 问语言 0.55 + 过了 0.6 秒计时发三个点、等它落地 + 回复 0.55；线上热点击 0.60 秒与实验栈一致。本地库读取
（未告知结果、公司、账套候选）合计几毫秒，不是瓶颈。

改法（`line.user_language`）：问过的语言另存 30 天；一小时缓存过了先用它，同时排一个短任务重问（`refresh_language`，按人去重），
下一条就用新的。从没问过的人（及上线后每人第一次缓存过期前没有 30 天副本时）照旧当场问一次。行为上唯一的差别：手机改了语言，
最多晚一条消息生效（原来最多晚一小时）。

## 同类核对

| 入口 | 经共用层 | 说明 |
|---|---|---|
| ERP：采购 / 销售录单、绑定、富菜单各格、收款各步与确认卡、盘点、使用手册 | 是 | `pearnly_core.line.webhook` → 道 → `_dispatch_with_feedback` → `integrations.handlers.handle` |
| Cowork：录入、复核卡（保存 / 取消 / 查看结果）、选择步骤、出卡前提问、工作协调、使用手册 | 是 | 同上 → `pearnly_cowork.line.handlers.handle` |
| DMS：客户资料、订车、查询、【查看结果】 | 是 | 同上 → `pearnly_dms.line.handlers.handle` |
| 群组 / 多人聊天里的事件 | 否（不进道） | 没有用户，照旧在 webhook 里当场处理，不判连点；三个产品目前没有群组业务 |
| 后台结果推送（识别完出卡、写账结果） | 不适用 | 不是用户点按，不经分派 |

三个产品 `hooks.py` 只登记 `pearnly_line_handlers` 一处，验签只有 `pearnly_core.line.webhook` 一处（`identity.py` 的是 LINE 登录）。
语言改法同样三产品共用（各产品处理入口都调 `line.user_language`）。

## 验证

- 单测（线上同版镜像离线跑）：`tests/test_line_lane.py` 43 条（新增连点 10 条：12-16 实况三连点 + 22 秒后再点、取消双击 + 隔一段再点、
  看过回复再点、A/B/A、同一选日期按钮不同日期、同一句字、连发图片照收并打断、Redis 不在照常、丢弃后道顺序与释放、标记不存原文；
  语言 5 条），`tests/test_line_search_and_loading.py` 21 条（新增按钮秒回不出三个点），`tests/test_erp_collection_line.py` 89 条、
  `tests/test_line_lane_phase2.py` 7 条、`pearnly_erp_portal.integrations.test_line_intake` 85 条（【继续】数据带 `n`），全过。
  `scripts/test-dms-line-runtime.py` 在 main 上同样 1 失败 10 错（`pearnly_core` 无 `line_surfaces` 等，离线镜像环境），本分支结果相同，存量。
- 本机实验栈 `pearnly-lrt-lab` 流程：`erp.line.lane`、`cowork.line.lane`（新增格 ⑥：点下时刻按线上投递 1.7 秒设，2.1 / 2.2 秒连点三下只回第一下、
  再隔 20 秒照常回；取消 0.8 秒双击只回一次；格 ① 同一人同时 10 张全收 10 张卡）、`erp.line.collection`、`erp.line.stocktake`、`erp.line.stocktake.phone` 全过。
- 没测到：真机（三星 LINE）连点与菜单响应——要用真实官方号与真实投递，由主会话排；线上 LINE 来回 0.55 秒是按线上数据反推，未直接测（不连生产）。

## 共用件连带回归（`scripts/check-impact.py`，共用件 line 18 个入口、transaction 新调用方已登记 not_entries）

| 入口 | 结果 |
|---|---|
| erp.line.webhook-sim / cowork.line.webhook-sim / dms.line.webhook-sim | 通过（实验栈 `scripts/smoke/line_flow.py`；实验栈没配 LINE 频道，外壳把令牌换成假的再跑同一脚本：每条都回、三个点不在回复之后） |
| erp.line.collection | 通过（离线 `test_erp_collection_line` 89 条 + 实验栈流程） |
| erp.line.stocktake（流程 erp.line.stocktake / .phone） | 通过（实验栈流程） |
| control.line.channel | 没测到：本次没改频道保存 / 开户 / webhook 地址 |
| erp.line.chat、cowork.line.chat、dms.line.chat、dms.line.scheduled、dms.roster.line-oa、shared.desk.liff-boot、erp/cowork.line.stocktake.liff-camera、erp/cowork.line.item-questions、erp/cowork.line.precheck-questions、dms.ocr.id-card、dms.execution | 没测到：要真 LINE 官方号与三星真机，由主会话排 |

## 真机记录（12-17 测试机1 实时源码栈，分支 8d57cad32，线上镜像 b27e0159）

- 真机记录 | erp.line.postback.erp_cancel | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 卡片【取消】回「已取消」，同一张卡隔 10 秒以上再点照 11-19 回状态；卡片按钮按下后 LINE 立即插入气泡、卡片上移，adb 第二下点不到同一按钮，双击判定改在富菜单 0.8 秒双击验证（第二下 ignored repeat、只回一次） |
- 真机记录 | erp.line.postback.erp_save | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 卡片【保存】后收单 confirmed、回「录入中」；写进 Express 要测试机 CC 连副本，未测写入 |
- 真机记录 | erp.line.postback.erp_item | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 识别后先问仓库，点快捷按钮（11:18 那一下送达晚，LINE 补发后照常处理），连续几道同名【新建】按钮各自照常接收 |
- 真机记录 | erp.line.postback.precheck | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 识别后问「进项税：记入费用 / 抵扣」，点【抵扣】后接着问物料，问完出卡 |
- 真机记录 | erp.line.menu.manual | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 富菜单「使用手册」→ 分类 → 主题 → 打开 YouTube 视频 |
- 真机记录 | cowork.line.postback.cowork_save | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 卡片【保存】照常回话：「CC 桌面版不在线，无法读取此账套的科目表」；写进 Express 要测试机 CC 连副本，未测写入 |
- 真机记录 | cowork.line.postback.cowork_cancel | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 卡片【取消】回「已取消」 |
- 真机记录 | cowork.line.postback.precheck | 2026-12-17 | c51f4b67a | 三星 SM-A146P · LINE | 通过 | 借 device-backlog 的 cowork 栈（CC 连副本、Express 开 70EXP），live 换成本分支：识别后先问「进项税」点【抵扣】，再连问三道「科目」（同名按钮各自照常接收），问完出卡、卡上列出答过的结果 |
- 真机记录 | dms.line.menu.manual | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 富菜单「使用手册」→ 主题 → 打开 YouTube 视频 |
- 真机记录 | dms.line.stock-report | 2026-12-17 | 8d57cad32 | 三星 SM-A146P · LINE | 通过 | 报表查询 → 库存停放报表 → 全部，照常回「没有可显示的车辆」；副本没有车辆数据，「还有结果」翻页没测到 |

另测（不在地图行里，三星真机、各产品测试栈事件行读回）：

| 场景 | 结果 |
|---|---|
| ERP 富菜单「收款录入」间隔 2.25 / 2.16 秒连点三下 | 只回一次「选择公司」；事件 1 done + 2 ignored(repeat) |
| ERP 再隔 20 秒以上点同一格 | 照常回 |
| ERP 富菜单「收款录入」0.9 秒双击 | 只回一次；第二下在第一下还没处理完时就到了，记 ignored(repeat) |
| ERP 富菜单 0.3 秒双击 | LINE 自己只投来一条 |
| ERP 采购连发两张图 | 两条事件都 done、两张收单都建了（一张出题、一张「排队中」）|
| ERP 语言缓存 1 小时那份删掉、30 天那份在时点「收款录入」 | 0.53 秒处理完（热缓存 0.52 秒），后台 `refresh_language` 同时跑完、1 小时缓存补回；第一次试是 3.1 秒，复现一次是 0.53 秒，判为偶发 |
| Cowork 富菜单「采购销售录入」间隔 2.1 / 2.3 秒连点三下，再隔 20 秒点 | 只回一次，20 秒后照常回 |
| Cowork 连发两张图 | 两条事件都 done，两张都识别；内容相同，按查重只出一张卡 |
| DMS 富菜单「使用手册」间隔 2.2 / 2.3 秒连点三下，再隔 22 秒点 | 只回一次，22 秒后照常回 |
| 翻页【继续】（ERP 一次放出超过 5 张卡）| 没测到：真机上造不出一次排队 6 张以上的情形；离线单测与流程覆盖 |

没测到（并入 1.12.28 发版检查）：ERP 卡片保存后的写账结果、Cowork 卡片保存的写账——12-17 12:11 借栈时 CC 连着副本、Express 开着，Cowork【保存】回「失败 · CC 桌面版版本过旧，请更新后重新提交」（测试机 CC 1.12.27，当前代码要新版），按钮本身照常回话。
没测到（原因）：卡片按钮双击——LINE 按下即插入气泡、卡片上移，第二下落不到同一按钮，双击判定改在富菜单 0.8 秒双击验证；翻页【继续】连点——真机造不出一次排队 6 张以上，DMS 副本无车辆数据，由离线单测与流程覆盖。
