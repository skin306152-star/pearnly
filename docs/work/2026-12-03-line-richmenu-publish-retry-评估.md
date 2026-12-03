# 需求影响评估：LINE 富菜单发布遇 5xx 不重试（主线总表第 12 条，原开工顺序 0b）

窗口 7（12-03），基线 `8cc7980d0`（= 当时 origin/main），分支 `pearnly/keen-goodall-ac5633`。

## 0. 需求原文与理解

- 原话：12-02 晚部署停在 ERP 富菜单（erprec 频道 LINE 回 `HTTP 500 {"message":"Internal Server Error"}`），用户：「为什么会500要查清楚啊，不能每次都收工补啊」。
  主会话任务书五项：① 5xx / 读超时有限次重试并退避；② 报错带方法、路径、第几套；③ 演示站 / 无关站点失败不挡正式租户（保留测试租户先发作演练）；
  ④ 部署脚本富菜单一步失败后能只续跑剩余步骤；⑤ 顺带：图没变不重传、旧富菜单清理。三产品共用一处。
- **500 查到的事实**：
  - 来源是 LINE 接口本身（我们的代码把非 200 原样抛出，正文就是 LINE 的 `Internal Server Error`）。LINE 官方《Retry failed API requests》写明 500 属于可重试错误、下一次请求可能成功。
  - 同一频道同一操作：21:46 只读 check 无报错、60 套旧菜单都在（失败在建新菜单 / 传图阶段、还没切换），22:18 同一频道一次发布成功、0 次重试 → LINE 端偶发。
  - 我们这边让它变成「部署失败」的是三处结构问题：底层 `line.request` 只在「请求没发出去」时重试，LINE 回 5xx / 读超时直接抛；
    一站 ~180 次串行请求（ERP 60 套 × 建 / 问图 / 传图），任一次偶发即整站失败；`line_surfaces sync` 一站失败就停，后面 6 个站点 not_run、Cowork / DMS 也不跑。
  - 查不到的：具体是哪一次调用（报错没带方法与路径）、LINE 那边的请求号（没记 `x-line-request-id`）。本次补上，下次出现可直接给 LINE 支持查。
- 不在范围：开户 `set_line` 首次发布流程、webhook 收发重试（`line.reply/push` 有自己的 retry_key 规则，不动）、富菜单内容与图。

## 1. 现有同类与复用

- 三份几乎相同的 `_request` + `publish()` 循环：ERP `integrations/line_menu.py`、Cowork `line/menu.py`、DMS `menu/rich_menu.py`；
  共用的只有 `pearnly_core.line.request`、`line.rich_menu_has_image`、`pearnly_core.line_surfaces`（部署同步）。
- 结论：新建共用模块 `pearnly_core/line_surfaces/rich_menu.py`（文件头写明三产品共用），放：
  `call()`（带重试、带方法路径的报错，取代三份 `_request` 的主体）、`publish_set()`（建 / 补图循环，带「第几套」）、`UserRejected`（DMS 原有的类搬进来，DMS 原名保留为别名）、`prune()`（旧套清理）。
  三产品 `_request` 变成一行转发（保留函数名：`menu_surface`、`scripts/dms-line-lab-account.py`、测试都在用），`publish()` 改调 `publish_set()`，菜单内容 / 命名散列一个字节不变（不会触发重发）。

## 2. Frappe 原生能力

- 不涉及界面；Frappe 没有 LINE 客户端。沿用现有 `requests.Session` 与站点配置 `update_site_config`。

## 3. 按类通用

- 类：「对 LINE 富菜单接口的所有调用」——发布、只读对照（drift / explain / 部署预览 surfaces-plan）、个人菜单挂载 / 摘除（webhook 后排队的 sync、部署重挂）。全部走 `call()`，一起获得重试。
- 重试规则（发布与挂载都是幂等写，重试安全）：5xx、429、读超时、连上后被断开 → 最多 4 次，间隔 2 / 5 / 15 秒（单次调用最坏多等约 22 秒）；4xx（除 429）不重试。
  两个幂等细节：建菜单 POST 若 LINE 实际建成却回 5xx，重试会多一套同名孤儿（无害，下次按名复用其一，清理命令会删）；
  传图 POST 若实际已传上却回 5xx，重试得到 400「already been uploaded」→ 按成功处理。
- 同类的 `line.push/reply`、`get_profile` 等不改（消息类重试会重复发消息，LINE 文档也特别提醒）。

## 4. 上下游数据

- 站点配置 `pearnly_erp_line_menus` / `pearnly_cowork_line_menus` / `pearnly_dms_rich_menus` 形状不变；清理方案要的新键 `<CONFIG>_previous`（publish 写新配置前把旧的存一份，只留最近一版）新增、登记产品地图配置分类。
- Express / CC 桌面版 / 载荷：不涉及。

## 5. 隔离与权限

- 每站只用本站频道令牌（不变）。清理按「频道」汇总保留集合（同频道多站点如 testalpha / testerp），任一站读不全该频道整体跳过；只删本产品前缀 `pearnly-erp-` / `pearnly-cowork-` / `pearnly-dms-` 的套。

## 6. 入口

- 用户可见入口无变化（LINE 富菜单内容不变）。运维入口：`python -m pearnly_core.line_surfaces sync/check/restore`（行为改，见下）、新增 `prune`；`deploy.sh` / `deploy-run.sh` 新增续跑。

### ③ 站点顺序与失败策略（建议）

- 保留：测试租户（test 开头）排最前。**测试租户失败 = 演练没过 → 照旧立刻停**，正式租户一个不动（代码 / 图有问题时在这里拦住）。
- 改：测试租户全部通过之后，其余站点（正式、演示 erprec 等）**逐站独立**——某站重试用尽仍失败，记进 `failed`，继续下一站；最后退出码 1。
  不靠写死演示站名单（代码里没有「演示」这个属性），失败站点不切换配置（发布只在 60 套全部建好后才切），用户看到的仍是完整旧菜单。
- `deploy-run.sh` surfaces 步骤：三个产品都跑完再判定（现在 ERP 失败 Cowork / DMS 就不跑），任一失败 → `failed surfaces`。

### ④ 续跑（建议）

- `deploy.sh --tag <标记> --digest <sha256> --skip-stage --resume`：读服务器上这次的状态，只允许从 `failed surfaces` / `failed foundation` / `failed readback` 续（三个产品已激活之后的步骤），
  其它状态拒绝并说明。`deploy-run.sh` 第 3 个参数 `--from <步骤>`：照跑 revision / sync-tooling（核镜像，秒级），跳过 config / plan / 三个产品激活，
  但先核三个产品 web 容器确实是这份镜像（不是就停）；`since` 沿用原部署那次（回读看的 Error Log 时间窗不变）；surfaces 已发布的站点无漂移自动跳过。
  不重新激活、正式租户不再进维护。`deploy.sh` 的「failed surfaces」提示改成给这条命令。

## 7. 共用件与连带回归

- `check-impact.py` 命中共用件 `line`（18 个入口）：本次只改富菜单调用与部署同步，不改 webhook 收件 / 按用户一条道 / reply-push；
  受影响的实际是：三产品 LINE 富菜单挂载（`*.line.chat` 里的「富菜单」部分）、部署 surfaces。新模块补进 `scripts/impact/shared-parts.toml`。
- 离线测试扩 `tests/test_line_surfaces.py`（频道替身加「第 N 次回 500 / 读超时 / 传图回 500 但已传上」）与 `scripts/production/test-deploy-run.py`（续跑、多产品都跑完再判）。

## 8. 存储与成本

- LINE 调用：重试只在出错时多几次；⑤「图没变不重传」的实情：LINE 富菜单建后不可改、图不能跨菜单复用，**新建的套必须传图**，菜单内容没变的套本来就复用不传。
  能省的是「刚新建的套不再 GET 问有没有图」（新建必然没图），每站发布 180 → 约 120 次请求（ERP 每站约 6 分钟 → 约 4 分钟，8 站省约 15 分钟）。已有的套仍要问（上次可能建了没传完）。
- 清理：LINE 每频道上限 1000 套；ERP 每次改图每频道 +60。无新增固定月费。

## 9. 删除、作废、追溯

- 清理命令默认只读演练，`--apply` 才删，不进部署自动流程，由主会话在部署回读通过后手动跑；保留 = 频道内所有站点的当前 + 上一版配置 ∪ 官方号默认菜单 ∪ 全部有效绑定用户挂着的；
  删完回读 `drift()` 必须仍一致。删了的套不可恢复，所以「上一版」之前的 BEFORE 回退点会失效（12-01 方案已接受的取舍）。
- 登记 `scripts/external-writes.toml`（DELETE richmenu）。

## 10. 文案与官方 UI

- 无界面文案。日志 / 报错为英文运维文字（同现有 SUMMARY / FAILED 行），不进 check-copy。

## 11. 测试与验收

- 离线：重试（500 两次后成功、用尽后报错带 `POST richmenu/{id}/content`、第 17/60 套 `en:purchase`、请求号）、4xx 不重试、传图 5xx 后 400 当成功、
  sync 测试站失败即停 / 正式站失败继续、清理保留规则（前缀、当前、上一版、默认、挂着的、读失败跳过、共用频道）、续跑参数与镜像核对。
- 闭环验收（要借资源，先问主会话排队）：testenv lab-start erp 后对 ERP-TEST 频道 `sync`（换一张格子图触发发布，或用测试注入一次 500 的开关只在测试栈打开）→ 读回配置与 LINE 列表一致、三星看富菜单；
  `prune` 演练对测试频道列清单，`--apply` 只在测试频道跑并读回。生产只读数一下各频道现有套数（方案「开工前先做」）需要生产 SSH 一次。
  `deploy.sh --resume` 无法在生产外真跑，用 `test-deploy-run.py` 的假 docker 覆盖 + 下次正式部署时验证。

## 12. 要问主会话的点

| # | 问题 | 我的建议 | 不定的影响 |
| --- | --- | --- | --- |
| 1 | 测试租户通过后，正式 / 演示站点逐站独立、失败继续，最后整体 failed——可以吗？ | 可以（不写死演示名单） | 维持现状 = 一个频道偶发就挡全部 |
| 2 | 续跑做成 `deploy.sh ... --resume`，只允许从 surfaces / foundation / readback 续 | 是 | — |
| 3 | 旧套清理（prune）这批一起做，还是拆出去？ | 一起做，默认只读、不进部署；生产只读数套数借一次 SSH | 拆出去要多一次合入 |
| 4 | 生产只读 SSH 一次数各频道套数；testenv lab-start erp 做发布闭环 | 请排队 | — |

## 13. 工作量与排期

1. 共用 `call()` / `publish_set()` + 三产品改接 + 离线测试：约 1.5 小时。
2. sync 顺序策略 + deploy-run / deploy.sh 续跑 + 测试：约 1.5 小时。
3. prune + `<CONFIG>_previous` + 测试 + 登记：约 1.5 小时。
4. 闸门 + 候选检查（机器约 30–40 分钟）+ code-review + 测试栈闭环（排到资源后约 1 小时）。

## 14. 主会话审定与追加（12-03）
- 第 12 节四点全部同意：测试租户失败立即停；之后各站独立；续跑只从 surfaces / foundation / readback 接；prune 这批一起做。
- **用户 12-03 定（主会话转达，复述后用户回「对，按这个做」）**：每次发布富菜单，新套建好、用户已切换、回读一致之后，
  **自动删掉**这个频道里我们以前建的、当前没被引用的旧套；三个产品共用这一处，进部署流程，以后部署自动执行，**不再每次问用户**。
  用户的授权就是这一句。现存的旧套在下次部署时按同一规则顺带清掉。
  - 前缀按产品 `pearnly-<产品>-`，只删本产品的（有个测试频道里还有 5 套 DMS 的菜单，Cowork 那一步看不到 DMS 引用了哪些，不碰）。
  - 「正在用」= 该频道所有站点的当前配置 + 上一版配置（BEFORE 回退点，主会话同意）+ 官方号默认菜单 + 有效绑定用户身上挂着的；每个频道最多留两版。
  - 发布失败、没跑到、回读不一致的站点所在频道不删；测试租户的频道先删（演练），演练频道有删除失败或删后回读不一致，正式租户的频道一个都不动。
  - 上限保护：一个频道要删的超过「总数 − 正在用的」，或正在用的一套都读不到，就停下报错、该频道不删。
  - 每个频道一行 `PRUNE`（删前、删后套数，正在用几套，删了几套，失败几套）进部署日志。
  - 实现：`line_surfaces/__main__.prune_channels`，`sync` 末尾自动跑；`prune` 子命令仍可单独只读演练。
- **现状读数**（12-03 17:03 生产只读，窗口 11 代跑，只调 GET）：频道之间没有共用。ERP 9 个频道中，7 个各 177 套、testerp 210 套、
  另 1 个 60 套，正在用的都是 60 套；Cowork 两个频道 92 / 73 套（正在用 28）；DMS 两个频道 25 / 30 套（正在用 8）。
  下次部署第一次清理约删 ERP 117×7 + 150、Cowork 64 + 40、DMS 17 + 22，共约 1100 次 DELETE，按每次 1–2 秒，surfaces 步骤多约 20–35 分钟；之后每次只删上上版（ERP 每个频道 60 套）。
- **LINE 配额（12-03 晚，窗口 5 在 testerp 实测）**：一口气删 149 套，几乎每次 DELETE 都回 429。LINE 官方 rate limits 表：「建富菜单 / 删富菜单」
  每个频道每小时合计 100 次（令牌桶，约每 36 秒补 1 个），不能调高。改法：一次部署每个频道最多删 35 套（`prune.PER_RUN`，给同一次部署里发布新建的
  60 套留余量）；删除碰到 429 立即停、不算失败，剩下的留给下次部署（PRUNE 行写 `left` 与 `rate_limited`）；发布这类必须做完的调用，429 按补令牌的
  速度等（40 / 60 / 90 秒，`rich_menu.RATE_DELAYS`），不再用 2 / 5 / 15 秒。积压的旧套因此分几次部署删完（ERP 各频道约 4 次、testerp 约 5 次）。
- 同一次实测（窗口 5）：149 套逐套重试 429 跑了约 10 分钟，释放发布锁时 `LockNotOwnedError`，整个频道记失败、汇总写 `deleted 0`，实际删了 129 套
  （正在用的 60 套全在）。已改：一次最多删 35 套、429 立即停（几十秒内做完）；删完后锁释放出错照样报实际删了几套，PRUNE 行另记 `lock_error`。

## 15. 真机记录（窗口 5 在拼车里测，12-03）
被测提交 71d2c024a 之后本分支只改了删旧套的限额、429 即停和锁出错时的计数（`line_surfaces/{rich_menu,prune,__main__}.py`），不碰菜单内容与 LIFF / 盘点入口。

真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-03 | 71d2c024a | 三星 SM-A146P + 测试机1 全屏码图 | 通过 | 拼车 train-1203-cowork 2208042cc：Cowork-test 富菜单「库存盘点」→ LIFF 打开盘点 → 开始盘点 → 扫码 → LINE 原生授权「仅允许本次」→ 出画面 → 读出 EAN-13 → 认出对应商品，关弹窗不记数
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-03 | 71d2c024a | 三星 SM-A146P + 测试机1 全屏码图 | 通过 | 拼车 train-1203-erp 36b0a67ae：ERP-TEST 富菜单「盘点」→ LIFF → 新建盘点单 → 开始盘点 → LINE 原生授权 → 读出 Code128 → 认出对应物料，不记数
真机记录 | erp.line.menu.manual | 2026-12-03 | 71d2c024a | 三星 SM-A146P | 通过 | 拼车 train-1203-erp 36b0a67ae：sync 前、sync 并删掉 129 套旧菜单后各走一遍：富菜单 6 格（第 5 格锁）→「使用手册」→ 选功能 → 3 个视频按钮；点视频打开 YouTube

命令行（窗口 5）：testcowork / testerp `check` 均 drift []；testerp 只读 prune 210 / 正在用 61 / 可删 149；sync 发布 published false、清旧套实删 129（暴露 LINE 配额与锁计数两处，已在第 14 节修）。
