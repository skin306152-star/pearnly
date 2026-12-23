# LINE 登录 1 小时后再打开，页面进不去（D-65，2026-12-23）

起点 `fc2dc44c6`，分支 `pearnly/liff-token-1224-4531c9`，代码头 `b48f5bb1a`。

## 原因

- 实测（真 LIFF SDK 2.32.1 + 无头 Chrome，站点与 LINE 接口用替身，放一份两小时前的登录）：旧页面拿过期令牌换票，服务端 401，停在「此入口尚未为这个 LINE OA 开通」；ERP 手机盘点停在「请从 LINE 打开」加「尚未绑定员工账号」。
- 真机（device-line-2，2026-12-24 00:21，修复前的代码）：Mac 的 Chrome 登录约 80 分钟后重开编辑页，报的正是「此入口尚未为这个 LINE OA 开通」。电脑浏览器上自然过期，不是改坏令牌。
- 读 SDK 源码：`isLoggedIn()` 只看有没有访问令牌（LINE 文档：12 小时）；`getIDToken()` 原样给出存着的那张（1 小时）；`init()` 已登录时不换新的；登录回来时旧登录还在，也不兑换新令牌，所以必须先 `logout()`。
- 服务端：DMS 的「令牌验不过」「没带令牌」「票据过期」「没配 LIFF」「连不上 LINE」同一个码 `line_auth_required`，页面只有一句话可说。（我的账号页票据过期仍是这个码，它按状态码显示「链接已失效」，说得对，没动。）ERP 的「令牌验不过」和「没绑定」同一个出口（403）。
- LINE 文档没有写令牌过期该怎么做；用的是文档里的 `logout()` / `login()`，小窗里不能调 `login()`，按文档由 `init()` 自己登录。
- 登记时推断「LIFF 小窗碰不到」不成立：小窗把令牌存在会话里，开着超过 1 小时再刷新同样用旧的（真 SDK 替身环境复现，真机没核）。

## 改法

- 共用 `pearnly_core/public/line/sign-in.js`：初始化、登录、换票；服务端回 401 或 SDK 自己验出令牌无效，就重新登录一次再继续；五分钟内又被拒就停下说明，不来回跳。DMS 交接页原来那段 `init` 不返回的处理原样搬进来。
- 服务端分开回：要重新登录（401）、没绑定（403）、连不上 LINE（503）、站点没配 LIFF（原来那句）。日志只记 LINE 给的原因，不记令牌。
- DMS 编辑、差异修改、扫身份证三页：30 分钟的票据过期后刷新，自己回交接页换一张。保存途中过期只说明，不跳走，填的内容不丢。
- 新增三条文案（四语）：无法确认 LINE 登录 / 无法连接 LINE / 该 LINE 账号未绑定 DMS 用户。已有文案一条没改。

## 同类核对

| 入口 | 结果 |
| --- | --- |
| DMS 订车、客户资料、差异修改、扫身份证 | 都从交接页进，本次修 |
| DMS 我的账号、进入 DMS | 同一交接页，本次修；票据过期的提示原来就对 |
| ERP 手机盘点 `/stocktake` | 本次修；另外没登录 LINE、也没登录网页时，以前只提示，现在去 LINE 登录（与 DMS 一致） |
| ERP / Cowork 的 LINE 链接（`line_login.enter`） | 走 Keycloak 的 LINE 登录，不用 LIFF 身份令牌，不受影响 |
| 交接页发回聊天（`page_sent`）、门户出站（`liff.ts`） | 只用 `init`、发消息、开窗口，不拿身份令牌 |
| 控制面、CC 对话页 | 没有 LIFF 页 |

`getIDToken(` 登记进 `shared-parts.toml`，以后新页面自己拿令牌会被闸门点名。

## 验证

- `tests/test-line-sign-in-expired.cjs`、`tests/test-dms-liff-sign-in.cjs` 27 条；`scripts/test-dms-line-runtime.py`、`tests/test_line_stocktake_ticket.py`（生产镜像）。
- 真 SDK 替身：DMS / ERP × 浏览器 / 小窗，过期后都重新登录并进页面；票据过期刷新三页都能回来；一直被拒时停下。
- 没测到：修好之后在真 LINE 上过真过期，排在批三正式头的真机场，见下。

## 真机验法（真过期，不是改坏令牌）

被测头要含本次提交。用 testdms 专用测试操作员，不换绑。

1. 三星 LINE 内置浏览器打开站点直链 `/liff/dms-booking?draft=…`，登录进编辑页。用开发者工具读 localStorage 的 `LIFF_STORE:<LIFF ID>:decodedIDToken`，记下 `exp`。
2. 过了 `exp` 至少 2 分钟、离登录不到 12 小时，不清数据，从新卡再打开一次。
3. 应看到：转圈 → LINE 登录页（可能要点一次）→ 编辑页。访问日志：`browser_auth` 先 401 后 200；`decodedIDToken.exp` 是新的。
4. 同一浏览器打开「我的 DMS 账号」；ERP 用 testerp 的 `/stocktake` 做同样一遍。
5. 小窗：从卡片点「编辑」进页面，放到 `exp` 之后刷新一次，应能自己回来。
6. 电脑版 LINE（Mac 或测试机的浏览器）点「编辑」，登录后隔 1 小时再点一次。
7. 反例：登录页点取消，应显示「无法确认 LINE 登录，请从 LINE 重新打开。」

## 真机记录

共用 `line.py` 只动了身份令牌校验，发送与按钮没动，下面几行因此被带到：

真机记录 | cowork.line.postback.cowork_cancel | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | cowork.line.postback.cowork_save | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | cowork.line.postback.precheck | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | dms.line.menu.manual | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | dms.line.stock-report | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | erp.line.menu.manual | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | erp.line.postback.erp_cancel | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | erp.line.postback.erp_save | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
真机记录 | erp.line.postback.precheck | 2026-12-23 | b48f5bb1a | 未上真机 | 没测到：等网页批三集成后的真机 | 点一次，结果与原来一致
