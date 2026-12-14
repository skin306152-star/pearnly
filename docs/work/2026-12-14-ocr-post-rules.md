# 识别后三条规整规则（本方名称 / 分店号 / 全空明细行）与「单位」评估

- 分支：`pearnly/ocr-post-rules-1fbff6`，基线 `origin/main` = `a70570e4a`。状态：本地已提交、**未推送、未合入、未部署**。
- 来由：12-14 线上正式租户上传一份 25 页销售发票 PDF（每页一张、几乎相同，低清原件，分 4 批读）。票号、日期、数量、单价、金额、
  买方税号 25/25 全对，但：① 卖方名同一抬头两种写法（14 / 11）；② 买方分店 18 页 `00000`、7 页是文字「สาขา-…」；
  ③ 一页原件自带一行全空明细（品码 0、数量 0.00，无品名无金额）被判「明细不完整」转人工。不一致卡在批次边界，是模型调用之间的波动。
  用户 12-14 同意三条一起修。硬约束：只加识别结果出来之后的确定性规则，不改提示词、不换模型；按类通用；不加提示文案与确认步骤。

## 1. 落点（一处定义，各入口共用）

新模块 `apps/pearnly_core/pearnly_core/tax_documents/printed_parties.py`（纯函数，只依赖标准库）：

| 函数 | 作用 | 调用方 |
|---|---|---|
| `settle(doc, own_tax, own_name)` | 识别标准格式的一张单 → 规整后的副本：本方名称、两边分店号、去掉全空明细行 | Cowork `ocr/execution/claude.invoice`（录入工作台 / LINE / CC / 文件夹 / 销项税核查都经它）、ERP `recognition/claude.to_raw`（采购 / 销售，网页 / LINE / CC） |
| `branch_number(raw)` | 分店栏 → 5 位分店号 | 推送 `express_rules.push.field_clean.clean_branch_no` 改成薄入口调用它（原实现搬来，行为不变，词表只剩一份） |
| `blank_line(item)` / `without_blank_lines` | 全空明细行判定 | 推送明细闸 `push.common.extract_line_items`、复核提示 `contracts.line_items.review_status`、推送要人选的项 `push.choices`（4 处读明细） |

本方名称要主档名称：Cowork `ocr/execution/workflow._recognize` 取工作空间 `display_name`（等于站点名的默认值不用）；ERP 采购
`purchasing/recognition.recognise` 取 `ERP Company.company_name`，经 `recognition.policy.read_all` → `recognition.claude.read_all` 传下去。

## 2. 口径

### 规则 1 本方名称

- 本方税号（13 位、非全 0）与本公司税号一致时，本方名称换成主档名称：销售时卖方、采购时买方（采购先经原有 `with_own_buyer` 补买方税号）。
- 税号不一致、读不到、主档没名称（或 Cowork 工作空间名就是站点名）时不动。对方名称不动。
- 本方名称用到的地方（查清）：Cowork 识别记录与推送记录的卖方列（显示）、Cowork 疑似重复判据 `contracts/duplicates.py`（日期 + 卖方名 + 金额，
  两种写法会漏判）；推送载荷里本方名称不用（销售对方是买方、采购对方是卖方），对方匹配不用；ERP 采购的 `buyer_name` 只参与
  「写明买方」判定（买方税号已有，换名称不改结果）；ERP 销售的原始字段不带卖方名称（不涉及）。

### 规则 2 分店号

- 分店号只认数字，规范成 5 位；只写「สำนักงานใหญ่ / Head Office / สนญ …」的是 `00000`。
- 读成文字的（「สาขา-…」）不放进分店号，文字并进 `notes`（备注）；之后：名称里明确写总公司（สำนักงานใหญ่ / สนญ / head office）→ `00000`；
  票面另有数字分店号的用数字（数字优先于名称）；都定不了留空（`None`）走现有处理：推送时 CC 桌面版按税号 → 名称级联找档
  （`companion/master_create._find_code`），建档时没给按总店；不猜。名称里的「HQ」「本社」不算（普通商号里会有）。
- 买方、卖方两边同一套。
- **自相矛盾的印法（待主会话确认口径）**：票面名称后写「(สำนักงานใหญ่)」，税号后又印「สาขา-…」文字、没有分店号。我定的口径是 **`00000`，
  文字进备注**。理由：泰国税票上的分店要印 5 位分店号（สาขาที่ xxxxx），只有名字没有号码的「สาขา-…」在税务上不是可识别的分店（更像送货门店 /
  客户自己的门店称呼）；名称处明写总公司是买方身份。线上那份 25 张里 18 张模型本来就读成 `00000`，规整后 25 张一致。
  用例 `tests/test_ocr_printed_parties.py::Branch::test_head_office_name_with_a_branch_word_after_the_tax_id`。
- 「对方在账套 / 主档里已按税号存在的以主档为准」：识别这一层拿不到账套（纯函数），没在这里做；留空的分店号交推送时现有的按税号找档处理。
  若要在识别后就按 Express 客户档定分店，要动 Cowork / ERP 各自的主档读取，另评估（见第 6 节）。

### 规则 3 全空明细行

- 判定：没有品名；数量、单价、金额（及折扣）都空或 0；品码 / 条码空或全 0。认标准格式与 Cowork 两种键。
- 在识别转换时去掉（新记录的明细里就没有这一行，显示、推送、要人选的项都看不到）；推送明细闸与复核提示也跳过它（旧记录、其他识别路线同口径），
  推送明细闸保留原行号（每行的选择按原行号对应）。去掉后照旧逐行核、行合计照旧对税前额，对不上照旧转人工；只有全空行 = 没读到明细（表头模式）。
- 有品名的 0 元行（赠品）不属于本条、不动。现状供参考：推送明细闸对它照常收（数量 0 当 1，金额 0），复核提示不报，行合计不受影响。

## 3. 回放（549 份，离线，不调模型）

做法：甲骨文 gate 容器，同一份存档读法（`/opt/pearnly-claude-eval/runs-prod/replay/`，549 份 Haiku + Opus），
`origin/main`（`a70570e4a`）与本分支（`d100b8ffa`）各跑一遍 `gate.py invoices --replay`（test / ex / sm 三组，现行升级策略），
两边用同一份 `gate.py`（回放后的 `4b38babf4` 只改推送入口，不影响识别存下的结果）（本批给结果补了 `items` 条数与 `items_status`）；不调模型、实际花费 0。逐份逐字段比 Cowork 存下的记录与 ERP 采购结果，
test 组对金标。结果文件：`runs-prod/{test,ex,sm}-r1214{base,new}-{cowork,erp}.jsonl`。

| 组 / 产品 | 份数 | 有变化 | 原来对改后错 | 原来错改后对 | 无金标 |
|---|---|---|---|---|---|
| 金标 test / Cowork | 215 | 1 | 0 | 1（买方分店 `0001` → `00001`，金标 `00001`） | 0 |
| 金标 test / ERP 采购 | 215 | 0 | 0 | 0 | 0 |
| Express ex / Cowork | 250 | 1 | — | — | 1（买方分店读成 6 位 `000000` → 空；推送原本按 `clean_branch_no` 也当「没提供」，推送结果不变） |
| Express ex / ERP 采购 | 237 | 0 | — | — | — |
| 热敏 sm / Cowork、ERP | 86 / 86 | 0 | — | — | — |

- 「原来对、改后错」**0**；表头其余字段、票数、录不录、明细条数与明细判定逐格不变。
- 规则 1 在回放里不触发（闸门不带本公司税号与名称），由单测与第 4 节 25 张重算覆盖；规则 3 语料里没有全空行，回放无变化，由单测与 25 张重算覆盖。
- 升级率、每页成本：本批不动读法与升级策略，按构造不变（两边 `usd` 合计相同：test 2.4131 / ex 1.674 / sm 0.5314，是存档读法的原费用）。

## 4. 本批 25 张离线重算（只在本机算，结果不进仓库）

用 `~/pearnly-devtools/prod-ro-1214/ocr25.out` 里 25 张存下的识别字段，按「本方税号 = 卖方税号（销售）」、主档名称用占位值：

| 项 | 改前（origin/main 判定） | 改后 |
|---|---|---|
| 卖方名 | 两种写法 14 / 11 | 25 张同一主档名称 |
| 买方分店号 | `00000` 18 张、文字 7 张 | `00000` 25 张（文字 7 张移进备注） |
| 复核提示明细 | 不完整 1 张（空行那页） | 0 张 |
| 推送明细闸 | `incomplete` 1 张（转人工） | 25 张 `ok` |

线上已存的那一页（空行那张）：新代码的推送明细闸与复核提示跳过全空行，重新推送即可，不用重识别。

## 5. 同类核对

| 产品 × 入口 × 方向 | 规则 1 | 规则 2 | 规则 3 | 说明 |
|---|---|---|---|---|
| Cowork 录入工作台 / LINE / CC 上传 / 文件夹录入（采购 / 销售） | 生效 | 生效 | 生效 | 都经 `ocr.execution.workflow` → `claude.invoice` |
| Cowork 表格文件（Excel / Word）读法 | 不生效（不带本公司税号，原样） | 生效 | 生效 | `recognize_table` 原来就不传 `own_tax` |
| Cowork 销项税核查发票（对账中心） | 不生效（同上） | 生效 | 生效 | `recon_center.invoice_ocr`；分店空在核查里按总部（原有口径） |
| ERP 采购（网页 / LINE / CC） | 生效（买方） | 生效（卖方） | 生效 | `purchasing.recognition` → `recognition.claude.to_raw` |
| ERP 销售（网页 / LINE / CC） | 不涉及（原始字段没有卖方名称；入口不带本公司税号） | 生效（买方） | 生效 | `sales.recognition` |
| 推送 Express（Cowork / ERP，采购 / 销售，含旧记录） | — | `clean_branch_no` 同一实现 | 明细闸、复核提示、要人选的项跳过全空行 | `express_rules` |
| 推送 MR.ERP | — | — | 识别转换时已去掉 | MR.ERP 导入表读同一份明细 |
| 谷歌识别路线（已无租户使用） | 不涉及 | 推送时同一实现 | 推送 / 复核跳过全空行 | 识别转换不改 |
| DMS 身份证 | 不涉及 | 不涉及 | 不涉及 | 不是发票类 |

## 6. 「单位」字段评估（只读，未施工）

- **识别输出格式本来就有单位**：`claude_ocr/spec.py` 明细 schema 必填 `unit`，提示词也要求读（第 29 行）。25 张结果里没有，是因为
  **Cowork 转换时丢了**：`pearnly_cowork/ocr/execution/claude.invoice` 只取 name / qty / price / subtotal，Cowork 的 `LineItem`
  （`ocr/schema/invoice.py`，沿用谷歌路线的四个字段）没有 `unit`。
- ERP：`recognition/claude._lines` 已保留 `unit`，ERP 单据行有单位。
- 推送：`push.common.extract_line_items` 已读 `it.get("unit")`，Cowork 一直是空串；CC 桌面版按单位文字经 `stock_units.resolve` /
  `unit_code.resolve` 对账套单位表与存货主档（行上单位不是该存货的单位时写库存单位、记日志），非库存品建档时用行上单位。
- 加上要动：Cowork `LineItem` 加 `unit`、`claude.invoice` 带上、复核页明细表显示一列（产品地图）、Cowork 推送随之带单位；
  **不动提示词、不换模型、不加费用**（输出里已经有），金标闸门不打分单位（只需回放确认表头不变）。
- 风险：单位文字（ถุง 等）进 CC 桌面版后，非库存品新建档的单位、库存行的单位换算会变；要在测试机 T 账套各推一张库存 / 非库存票核写法。
- 建议：**做**（零识别成本，补齐 Cowork 与 ERP 的差异）；工时约：代码与单测 1 小时、回放 + 本机闸门候选约 1 小时（机器）、测试机推送实测约 1 小时。
  作为单独一批，不并进本批（本批只做三条规整）。

## 7. 检查与待补验

| 项 | 结果 |
|---|---|
| 单测 `tests/test_ocr_printed_parties.py`（19 例，每条含成功 / 不触发 / 边界） | 通过 |
| `tests/test_claude_ocr_rules.py`、推送明细 / 分店 / 预检相关测试 | 通过 |
| `tests/test_claude_ocr_products.py`（Cowork 转换用例，需 pydantic） | 本机无依赖，候选离线里跑（见下） |
| `scripts/check-architecture.py` / `check-copy.py`（新增 0 改动 0） / `check-impact.py` 登记 | 通过（登记补了 3 个调用方） |
| 本地全闸门 `gate.sh`（`941b6595a`） | exit=0，无 FAIL（日志 `~/pearnly-devtools/OPR-gate-941b659.log`）；第一轮查出的桩测试缺模块、i18n 词表豁免、共用件登记已当批修 |
| 候选离线 `cand-local.sh offline`（生产镜像 `b27e0159…`，`941b6595a`） | LANE EXIT 0，119 组（含 `test_claude_ocr_products` 的 Cowork 转换用例） |
| code-review（medium） | 1 条要修已修：旧记录带全空行时过账类型 / 要人选的项仍把它当一行 → 推送入口（mapper / sales_mapper / choices.resolve）统一 `fields_without_blank_lines`，加回归用例；2 条小问题不改：两边分店文字都并进同一备注、分不出方别（只作参考）；上线过渡期新旧记录卖方名写法不同，疑似重复的名称比对对不上旧记录（单号 + 税号判据不受影响） |
| 受影响 Flows | **没跑**：要起本机实验栈，按约定先问主会话 |

需要从真实入口补验（「没测到」不带着合入）：

| 入口 | 怎么验 | 状态 |
|---|---|---|
| Cowork 录入工作台上传（销售票，本公司做卖方） | 测试租户上传一份同抬头多页销售票，看卖方名、买方分店、明细；推 Express T 账套读回 | 没测到（要测试机 / 实验栈，等主会话排） |
| Cowork LINE 上传 | 同上一张走 LINE | 没测到 |
| ERP 采购上传（本公司做买方） | testerp 上传一张采购票，看买方名、卖方分店 | 没测到 |
| ERP 销售上传（买方分店印文字） | testerp 上传 | 没测到 |
| 线上那张空行单重新推送 | 部署后在原租户点推送 | 部署后 |
