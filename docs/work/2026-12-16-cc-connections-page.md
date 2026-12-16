# CC 设置「连接」页每类一行（12-16）

分支 `pearnly/cc-connections-page`（基于 `pearnly/cc-site-switch` 之后），随 CC 桌面版 1.12.28 同批上线。

## 用户口径

- 12-16 用户看了 ERP CC 连接页现状：「太凌乱了，没有按类分」；第一版（四组 + 组标题）看细图后改口「本地下面内容太多了，有添加，然后又有被添加的」；
  第二版效果图「按第二版做」。
- 每一类一行：MR.ERP → 本地 Express → 云端 Express → 电脑。本地 / 云端的行本身可点开：收起时只有一行，点开才看已添加的文件夹，
  每个文件夹再点开看年度（换行排开）。本地的文件夹只在本地那一行下面，云端的只在云端那一行下面。
- 「电脑」下同名几条（同一台电脑的两个 Windows 用户、换过设备密钥各登记一台）名下带出「最近登录 CC 的账号 · 最后在线时间」，只放值。

## 改了什么

| 入口 / 文件 | 改法 |
|---|---|
| `components/settings.tsx` `Connections` | 去掉单独的站点行与「Express 数据文件夹」行：站点（连接状态 · 站点名）并进「本地 Express」一行名下，暂停 / 断开在这一行「···」；「重新查找」「添加文件夹…」在这一行右边；用组件库 `Collapsible` 收起位置列表，每个位置一个 `Collapsible` 收年度（`.cc-settings-years`）。还没找到 Express 时一直展开。旧版桌面端（没有位置）展开后只写授权的数据根。改连本站那一行照旧在下面。 |
| `components/cloud-express.tsx` | 同样一行：没连「连接」，连上后点开看云端报的文件夹；展开箭头 `Caret` 放这里共用。 |
| `components/mrerp-connect.tsx` | 行首两个图标宽的空位，与下面两行名称对齐。 |
| `ComputerRow` / `computerCaption` | 同名时名下接账号与最后报到（`dayLabel` + 时刻，同「Windows 拦截了自动更新」那一句的时间写法）。 |
| ERP `masters/cc_service.computers`、Cowork `folder_intake/rules.computers`（`credentials.pool_peers` 多给 `user`、`last_seen`） | 电脑列表多回两个已有列：`user`（signed_in_user）、`last_seen`（UTC ISO）。只读。 |
| `i18n.ts` MESSAGES | 新词条 `localExpress`：本地 Express / Local Express / Express ในเครื่อง / ローカル Express（共用表，选公司那边可直接复用）。 |
| `globals.css` | `.cc-caret` 打开时转 90°、`--cc-settings-indent`、`.cc-settings-years`。 |

正式环境云端入口关着（`cc_desktop/cloud_entry.py`）：这页只剩 MR.ERP、本地 Express、电脑，排版正常（截图 `~/pearnly-devtools/conn-page-1216/真页面-1216/`）。不改连接逻辑、不加功能。

## 文案（check-copy --report）

新增 1 条：`assistant·MESSAGES.localExpress`「本地 Express / Local Express / Express ในเครื่อง / ローカル Express」（用户 12-16 审定第二版效果图）。
删掉的显示（不是改词条）：站点行下的「Express」/「MR.ERP · Express」小字、「Express 数据文件夹」那一行（词条 `st.expressFolder` 现在没有页面用，留在表里不删）。

## 同类核对

| 同类 | 结论 |
|---|---|
| Cowork / ERP 两模式 | 同一个组件，同一套 |
| 浏览器里的「连接」（WebConnections） | 只有 MR.ERP 与电脑，原本就每类一行；电脑同名带值同一个 `ComputerRow`，一并生效 |
| 选公司里的「Express」标签改叫本地 Express | 不在本次（另一窗口 express-local-cloud-copy 复用 `t("localExpress")`） |

## 检查与没测到

- 前端：tsc、`tests/test_assistant_ui.py` 289 项；`tests/test_erp_cc_companies.py`、`tests/test_cowork_folder_computers.py`（候选车道，要 frappe）补了 user / last_seen。
- 截图：本机开发展示页渲染真 `Connections` 组件 + 假桥数据（站点名显示 localhost），ERP / Cowork 收起 / 展开、云端开着各一张。
- 没测到：Windows 真机 CC 里的连接页（随 1.12.28 发版检查，在测试机 CC 设置 → 连接看收起 / 展开与「重新查找」「添加文件夹」照常）；共用件连带回归 manual 入口同上。
