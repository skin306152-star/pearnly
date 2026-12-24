# 「排队」用词统一；删两个打不开的旧页面

底：网页批三。用户 12-24 看过 9 处清单后原话「都按你的建议来」（经主会话）：统一成「排队中」那一套，泰文、日文按 LINE 上已在用的 รอคิว、待機中。

## 一、用词

| 处 | 词条 | 改前（中 / 泰 / 日） | 改后（中 / 泰 / 日） |
| --- | --- | --- | --- |
| 1 LINE 正在答别的票 | core `line.queue.waiting` | 排队中 / รอคิว / 待機中 | 不变（照它统一） |
| 2 Cowork 上传进度 | core `intake.wait.queued` | 排队中 / รอคิว / 順番待ち | 排队中 / รอคิว / 待機中 |
| 3 Cowork 对账列表的阶段 | cowork `cowork.recon.stage.queued` | 排队等待 / รอคิว / 順番待ち | 排队中 / รอคิว / 待機中 |
| 4 Cowork 对账进行中 | cowork `cowork.recon.live.ahead` | 泰文 อยู่ในคิว มีงานก่อนหน้า {0} งาน | 泰文 รอคิว มีงานก่อนหน้า {0} งาน，其余不变 |
| 5 Cowork 录入、识别忙时 | cowork `cowork.intake.waitingRoom` | 泰文 อยู่ในคิว ระบบจะส่งให้อัตโนมัติ；日文 順番待ち・自動で送信します | 泰文 รอคิว ระบบจะส่งให้อัตโนมัติ；日文 待機中・自動で送信します |
| 6 ERP 公司页同步状态 | erp `company.syncExpress.queued` | 排队中 / อยู่ในคิว / 待機中 | 排队中 / รอคิว / 待機中 |
| 7 CC 上传卡片 | `frontend/assistant/src/i18n.ts` RUN.queued | 排队中 / อยู่ในคิว / 順番待ち | 排队中 / รอคิว / 待機中 |
| 8 CC 引导卡，已交进写账队列 | core `guide.reason.already_queued` | 已排队 / อยู่ในคิวแล้ว / 登録待ち | 排队中 / รอคิว / 待機中 |
| 9 DMS 连接页主档读取状态 | dms `dms.connect.cache.state.queued` | 已排队 / อยู่ในคิว / 待機中 | 排队中 / รอคิว / 待機中 |

英文不变。中文变了的是第 3、8、9 处，登记在 `scripts/i18n/copy-approved.tsv`；其余只改译文，不用登记。

**有没有第 10 处**：四个 App 的术语表、翻译包、CC 网页、CC 桌面版按四语各写法全搜过，没有别的在用的。
- Cowork 翻译包里有一行术语表之外的旧行 `intake.wait.queued`（日文 順番待ち），与第 2 处同键，生成脚本不管它，手工一起改。
- 只剩在翻译包里、代码没有引用的旧行（`Queued, {0} ahead`、`This query is queued.`）不动。
- 意思不同、不动：等待电脑、待推送、识别排队超时、队列已满、管理后台的「加入队列」。

## 二、删旧页面

`frontend/src/pages/cowork/IntakePage.vue`、`frontend/src/pages/purchase/PurchasePage.vue`：全仓没有路由、导入、构建入口、检查登记指向它们，只有 `docs/work/` 的历史记录提到。删后 `frontend` 重新构建通过。

删后 `pearnly_cowork/intake.py` 的 5 个接口（建、确认、排队推送、列表、汇总）没有调用方，整份文件与两份早期样例脚本（`sample-cowork-slice.sh`、`sample-verify-frontend-slice.mjs`）一起删。

- 调用方核过：线上 CC 桌面版 1.12.49（标签 `companion-v1.12.49`）、第三批头 `455dbf61b`、线上服务端源码 `743ab595f`、hooks、定时任务、后台入队、LINE，都没有引用；`743ab595f` 上只有已删的旧页面在调。
- 没核到：线上调用量。
- `Intake Record` 单据类型和里面的数据不动，录入页的菜单权限还按它判。

另外三页同样没有路由、导入和构建入口，也删了：`NotBuiltPage.vue`、`dms/ConnectPage.vue`、`dms/RosterPage.vue`。DMS 的连接页和花名册用的是 Desk 那一套，行为不变。

只有这些旧页面用过、从 `main.ts` 走不到的 8 个部件也删了：`AccountMenu.vue`、`ChangePasswordDialog.vue`、`ShellBootCard.vue`、`useBoot.ts`、`boot-context.ts`、`icons.ts`、`nav.ts`、`shell.ts`。`push.application.api.cancel_prepared` 不删：两份实验工具脚本还在用。
