# CC 补齐 ERP · P1：供应商、客户引导与产品地图对账（2026-11-30）

分支 `pearnly/cc-erp-party-guide`，基 `origin/pearnly/train-1130` 97736a807（今晚合 main 后变基一次）。
评估：[CC 补齐 ERP · 单据与往来类](2026-11-30-cc-erp-parity-docs.md)（主会话 11-30 审定 P1 先开工）。

## 做了什么

- **两份引导声明**（`masters/cc_guide_party.py`：业务 id `supplier` / `customer`，菜单「供应商」「客户」，图标 truck / users），**一组产品函数**
  （`masters/guide_party.py`，按业务 id 分），只转调网页同一组函数：供应商 `purchasing.suppliers.list_suppliers / create_supplier / update_supplier`，
  客户 `masters.customers.list_customers / create_customer / update_customer`；税号查询 `masters.rd.lookup`（两页「查询」同一个）。
- 卡片：做什么（新建 / 编辑）→ 编辑时选那一条（网页列表同一个查询：本对话公司下、服务端搜索翻页、含已停用）→ 第二张卡税号（可不答）与分支机构类型
  （客户：类型），推荐网页弹窗默认 → 第三张卡名称（必答）与其余各格（照网页弹窗字段）→ 复核 → 确定 → 结果卡（共用 `guide.form_result`）。
  - 新建填了税号（客户是公司类型）：名称、地址、分支机构编号推荐税务局登记（点了才算）；地址没答按登记带出（同网页「查询」填表）；查不到不挡，
    复核卡税号一行写网页同一句原因。一次请求里同一税号只查一次（连不上税务局不缓存，否则每个推荐各等一个超时）。
  - 编辑：各格推荐现值，只交答了的字段（网页接口只改交上去的）；改成总部时清掉旧分支机构编号（同网页弹窗交空）。
  - 停用 / 启用是编辑里的「状态」一题（同网页弹窗「启用」勾选）；改成停用画成允许卡（只有「允许」）。
  - 隔离：选项、核码、读现值、确定都在 `masters.company.acting(本对话公司)` 下；主档按公司口径照 `masters.access`（账本档只给归属那家，本地档各家都能用）；
    权限由网页函数 `guard.require` 判，菜单 `allowed` 用同一能力码（`suppliers.write` / `customers.manage`）。
- **打字只读工具** `erp_parties`（`masters/cc_tools.py`）：列 / 搜供应商或客户，同两页列表；建、改、停用由描述指向引导卡。
- 只直写（`modes: ["chat"]`，代录不做主档，11-14）；三种账本的公司都给（主档不写账本）。
- 共用件只动了图标白名单：`declaration.py` ICONS 加 `truck`、`users`，同提交 `business-icon.tsx`（与库存窗口接缝约定第 3 节一致，已在约定文件登记）。

## 产品地图对账（ERP 基线 73 → 55，逐行依据）

| 行 | 补了什么 | 依据 |
|---|---|---|
| `erp.desk.pearnly-suppliers`、`.action.supplier.new` | `cc = ["erp_parties"]` | 本期供应商引导（打字入口 erp_parties） |
| `erp.desk.pearnly-clients`、`.action.client.new` | `cc = ["erp_parties"]` | 本期客户引导 |
| `erp.desk.pearnly-purchase.action.Delete` / `.Export` | `cc = ["erp_list_documents"]` | 已有「单据」引导删草稿 / 导出（11-25，`express/cc_guide_pending.py:35`，转调网页 `entry.delete_drafts` / `output.workbook`） |
| `erp.desk.pearnly-sales.action.Delete` / `.Export` | 同上 | 同上 |
| `erp.desk.pearnly-sales.action.Collection` | `cc = ["erp_collection_guide"]` | 已有收款引导（`collection/cc_guide.py:20`） |
| `erp.desk.pearnly-purchase.action.Payment` | `cc_na` | 付款先不做（用户 11-12） |
| `erp.desk.form-user.action.Save` | `cc_na` | 个人资料是本人设置；语言在 CC 用户菜单（评估 §2.3，主会话认可） |
| `erp.desk.pearnly-team` 与 `.Cancel` / `.Save` / `.team.new` | `cc_na` | 团队是管理员设置、涉及他人账号与密码（评估 §2.3） |
| `erp.desk.pearnly-home` 与 `.Delete` / `.home.ledger.export` | `cc_na` | 首页是多产品共用的计费页（用量、充值、套餐），涉及计费 / 付款，CC 不经手；同页 `home.billing` 等行原来就是这个口径 |

没动、留给后几期的（我这边 27 行）：采购 Amend / Cancel / Print / substitute_receipt / wht_cert（P2）、New / Submit（P3）；销售 Cancel / Print（P2）、
New / Submit（P3）；收银 recentOrders、小票、班次（P4）；任务 9 行（P4）；公司 Cancel / company.new / company.save / syncExpress（P4）。

## 新增文案（`check-copy.py --report`，基线 97736a80）

新增 26 条、改动 0、拦截 0：菜单 `guide.business.supplier / customer`（供应商 / 客户）、开场 `guide.open.*`（选择操作。）、步骤标题 `guide.step.supplier.*`、
`guide.step.customer.*`（全部沿用两页已有字段词：供应商名称、税号、分支机构类型、分支机构编号、电话、地址、备注、客户名称、客户类型、状态、操作）、
允许卡 `guide.consent.supplier.inactive`「要停用供应商吗？」/ `guide.consent.customer.inactive`「要停用客户吗？」，工具标签「列出了供应商或客户」；四语齐。
选项与复核用的词全部是已有词条（supplier.new、client.new、Edit、supplier.head / branch、supplier.active / inactive、client.party.*、*.lookup.*）。
标黄 R-DEV 2 条是「税号」步骤标题（与两页字段同词），照写。

## 验证

| 层 | 内容 | 结果 |
|---|---|---|
| 离线 | `tests/test_erp_party_guide.py` 25 条：菜单按能力码、代录没有；新建带出登记 / 用户填的优先 / 查不到不挡 / 一次请求只查一次 / 没税号不查 / 名称必答 / 分支编号只在分支问 / 税号被拒退回税号；编辑推荐现值、只交答了的、改总部清编号、停用允许卡、启用普通确定；隔离：别家账本档不列、核码不过、对话公司不能用拒、确定前被移走不写、无权限引擎拒、网页函数拒原因原样；客户字段映射、个人不查、客户停用；打字工具只读同形状 | 通过；已接进 CI（development.yml 引导那一步） |
| 本地全闸门 | `gate.sh`（development.yml 全部步骤） | 首跑 6 处（新测试没进 CI、循环查库注记、工具清单测试、覆盖总表测试的计数、翻译包没重新生成）已修；修后这几步重跑通过 |
| 候选离线 | `cand-local.sh offline`（生产镜像 4b5dec8b） | LANE EXIT 0（118 组，6605f96be） |
| 页面流程 | 自己的栈 pearnly-party-lab，电脑 + 手机 | 新流程 `erp.cc.guide.supplier`、`erp.cc.guide.customer` + 回归 `erp.cc.guide.company`、`erp.cc.guide.company-add`、`erp.cc.guide.documents`、`erp.party.dialogs`（网页两页）、`cowork.cc.guide.company`、`cowork.cc.guide.work`：18/18 通过（6605f96be）；审查修复后在 32343f953 重启实验栈网页进程（网页进程不自动重载）、重建前端后重跑 `erp.cc.guide.supplier`、`erp.cc.guide.customer`、`erp.party.dialogs` 8/8 通过 |
| 真机 | 不涉及：不写账本、不动 CC 桌面版与 LINE | — |

### 共用件连带回归（`check-impact.py`：命中 assistant，13 个入口；原因是 `declaration.py` 的 ICONS 加两个名字）

| 入口 | 结果 |
|---|---|
| shared.assistant / cc.assistant（对话页、业务菜单） | 通过（上面 8 条流程都从对话页点业务菜单进卡，两产品、电脑 + 手机） |
| erp.cc.companies（公司组、公司工具、添加公司） | 通过（erp.cc.guide.company、erp.cc.guide.company-add） |
| cowork.assistant | 通过（cowork.cc.guide.company、cowork.cc.guide.work） |
| erp.page.collections、erp.cc.collection、erp.cc.chat-push、erp.cc.stocktake、cowork.cc-chat.push、cowork.cc.troubleshooting、cc.operator.thread、cc.operator.start-card、control.assistant | 没测到：本次只给图标白名单加两个名字（纯字面量集合），这些入口不读菜单图标、不经新代码；离线全闸门与候选离线通过 |

## code-review（medium）

| 发现 | 真问题 | 修了 | 耗时 |
|---|---|---|---|
| 3 | 3 | 3 | 约 10 分钟 |

修：税务局查询一次请求只查一次（连不上时几个推荐各等 5 秒超时）；改成总部清旧分支机构编号；打字工具 start 非数字不报错。

## 限制

- 税务局查询在实验栈连不上外网，页面流程走的是不填税号的路；查到 / 查不到两条只有离线替身覆盖（同网页「查询」那颗按钮的现状）。
- 卡片一页一题：没答的可不答题在下一张卡上会再出现一次（引擎现状，不影响结果）。
