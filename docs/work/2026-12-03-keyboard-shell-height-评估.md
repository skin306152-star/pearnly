# 需求影响评估：手机键盘收起后页头被遮（外壳高度跟随可见区）

主线总表第 10 条。分支 `pearnly/keyboard-shell-height`，基线 origin/main 8cc7980d0。交接 `~/pearnly-devtools/handoff-1202/手机键盘外壳高度-交接.md`，
底稿 `keyboard-debug/fix-candidate.patch`（基于 075d7573b；三个文件在 8cc7980d0 上未变，`git apply --check` 通过）。

## 0. 需求原文与理解

- 用户 12-02 iPhone LINE 实测：表单页键盘收起后页头（标题 + 提交）回不来、「和以前一样」。录屏 `keyboard-debug/user-iphone-1630.mp4`、`-1632-overlay.mp4`、`-1704-v3.mp4`。
- 理解：百度键盘用自带「收起键盘」键收起、焦点不离开格时，iOS 可见高 734 < 整屏 768；Desk 外壳 `.main-section` / 侧栏定死 `100vh`，文档多出 34、停在 sy34 遮住页头。
  318bb4097 的兜底此时判 picking 跳过、之后不再核。
- 不在范围：CC 对话页（另有 `viewport.ts`，已在 a9cd97e4d 修）；CC 手机横屏键盘（总表第 14 条小项）；键盘开着时页头 fixed（12-02 主会话定不做）。

## 1. 现有同类与复用

- 复用共用件 `apps/pearnly_core/pearnly_core/public/desk/keyboard.js`（phone-keyboard），在其中加第 5 条；做法与 CC `frontend/.../viewport.ts` 一致（JS 写 CSS 变量）。
- 结论：扩展现有，不新建模块。

## 2. Frappe 原生能力

- Frappe 外壳 `.main-section`、`.body-sidebar` 由框架定死 `100vh`，没有原生的「跟随可见区」开关。
- 结论：只覆盖这三个外壳元素的高度（product.css 一条规则，限 `html.pearnly-page-fit body.pearnly-product-desk`），不改控件、不改布局。
  不用纯 CSS `100dvh`：v3 真机读数 dvh 在键盘弹起期间也会变，JS 变量能做到「键盘开着时不改」。

## 3. 按类通用

- 一类：所有手机 Desk 页（ERP / Cowork / DMS 三产品共用 pearnly_core）。外壳规则对三产品同时生效，不按页面单修。
- LINE 独立页（LIFF：DMS 编辑页、手机盘点）不走 `.main-section`，规则不命中；第 5 条只写变量，对它们无影响（要实测确认）。
- 电脑：模块只在 `pointer: coarse` 运行，不挂类，照原生。平板挂类，外壳 = innerHeight（通常等于 100vh）。

## 4. 上下游数据

- 纯前端外壳样式与滚动兜底，不涉及单据、库存、Express、CC 桌面版载荷、服务端。不涉及。

## 5. 隔离与权限

- 不涉及：不读写数据、不改接口。

## 6. 入口：网页、手机、LINE、拍照

- 手机浏览器（Safari / Chrome）与 LINE 内置浏览器打开的 Desk 页都受影响；LIFF 独立页、相机扫码弹窗（scan.css 60vh）要确认不受影响。CC 对话不涉及。

## 7. 共用件与连带回归

`check-impact.py` 命中 `desk-shell`、`phone-keyboard`，54 个入口（全部 Desk 页面打开类 auto：page / doc_detail 由流程覆盖；键盘 4 项 manual）。
交接列出的 9 类连带回归点逐个验（实测记录写进本任务记录 `docs/work/2026-12-03-keyboard-shell-height.md`）：

| # | 点 | 怎么验 |
|---|---|---|
| 1 | 手机整页列表：结果区高、勾表头时列表自滚区（list.js `set_result_height` 用 100dvh）、冻结表头 / 冻结列 | 流程 desk_list_frozen / desk_list_scroll；模拟器读数 |
| 2 | 弹窗：`.modal` 键盘时外框缩可见区（第 2 条）、按台记录弹窗里的列表、日期格弹窗 | erp.keyboard.*；模拟器 |
| 3 | 盘点明细 `p.table` 封顶高（product.js `fit_height`，`100vh - 260px`） | erp.stocktake.detail-scroll |
| 4 | 表单页：采购 / 销售新建分区导航 sticky（按 `.main-section` 滚）、页头 sticky、Cowork 录入复核 | erp.purchase.create、cowork.keyboard.intake |
| 5 | 手机侧栏抽屉、头像账号区 | 模拟器截图 + shared.user-menu 离线 |
| 6 | LIFF 独立页、相机扫码弹窗 | dms.keyboard.editor；模拟器 |
| 7 | iOS Safari 地址栏伸缩时外壳跟着变不抖；转屏重取 | 模拟器 Safari 读数 |
| 8 | 安卓 resizes-content：键盘弹出期间不改外壳，收起后恢复 | 三星真机（要借，先问主会话） |
| 9 | 电脑不变（不挂类）；平板挂类、外壳 = innerHeight | 流程桌面宽 + 模拟器 iPad |

注意：sales.css / purchase.css / intake.css 里内层 `calc(100vh - …)` 是电脑宽的分栏高，手机宽不命中；施工时核对一遍手机宽是否有用到，有就记录。

## 8. 存储与成本

- 不涉及：无数据、无外部调用、无固定月费。

## 9. 删除、作废、追溯

- 不涉及。

## 10. 文案与官方 UI

- 无界面文案变更。官方组件不动，只覆盖外壳三元素高度（product.css 一条规则，写明原因）。

## 11. 测试与验收

- 单测：tests/test-desk-keyboard.cjs 加 1632 录屏回放 + pending 重核两条（底稿已有，旧代码回放不过）。
- 流程：上面 9 类对应的流程在本机回归实验室或 GitHub `flows.yml` 跑。
- 模拟器：iPhone 17 模拟器（Safari + 仿 LINE 宿主）读数，第 1–7、9 类。
- 真机：iPhone LINE（百度键盘收起键 + 系统键盘 ✓ 各一次）要请用户录屏，页面挂只读读数浮层（只挂测试副本，不进分支）；三星 Chrome / LINE 我自测。
  两者都要借 testenv（lab-start erp 或 cowork）与三星，先问主会话排队。
- 验收：用户 iPhone 录屏看页头在、黄框 sy0 / doc = client。

## 12. 要问用户 / 客户的点

无产品口径问题。需要主会话排的资源：testenv 副本（挂浮层）、三星、用户 iPhone 录屏一次。

## 13. 工作量与排期

1. 应用底稿 + 单测 + 本机闸门：约 20 分钟机器时间。
2. 模拟器 9 类读数与截图：约 1 小时。
3. 流程（受影响 9 条左右）：本机约 30 分钟或 GitHub 托管机器。
4. 候选检查（cand-local）：只改前端静态文件，照要求跑一遍约 20 分钟。
5. 真机：等资源排队；用户录屏一次约 5 分钟。
6. code-review medium，交付等「可以合」。
