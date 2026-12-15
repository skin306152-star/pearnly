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
- 读成文字的（「สาขา-…」）不放进分店号（原文另存，见下「分店原文」）；之后：名称里明确写总公司（สำนักงานใหญ่ / สนญ / head office）→ `00000`；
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
| 买方分店号 | `00000` 18 张、文字 7 张 | `00000` 25 张（文字 7 张原文另存 `buyer_branch_text`） |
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

## 5b. 本公司按「这次上传所属的公司」（主会话 12-14 追加，与规则 1 同一落点）

**现状（改前）**：Cowork 各入口识别时的本公司税号都取站点级工作空间（`ocr/execution/workflow._recognize`）。事务所一个工作空间
管几家客户公司时，工作空间税号是事务所的或是空的，12-03 定的「采购票面出现本公司税号按完整税票、销售卖方即本公司」对客户公司不生效。

| 入口 | 建识别批次 | 批次上记的公司 / 账套 |
|---|---|---|
| 录入工作台（`ocr/api.submit`） | `ocr.execution.service.submit` | 新建录入选的连接 + 账套 |
| LINE（`line/intake`） | 同上 | 选了推送目标时记；「仅识别」不记 |
| CC 对话工具（`assistant/tools._submit`） | 同上 | 带了账套时记；「仅识别」不记 |
| CC 代录（`assistant/operator_source`） | 同上 | 公司的现用账套（`intake_target`） |
| 文件夹 / 定时任务（`folder_intake/pump`） | 同上 | 规则的连接 + 账套；跟随公司当年账套、没写账套号的规则不记账套 |
| ERP 采购 | `purchasing.recognition` | 已按 `ERP Company` 取（12-03 起） |
| ERP 销售 | `sales.recognition` | 不传本公司税号（原始字段没有卖方名称，票种判定也不用），本批未改 |

另：Cowork CC 对话工具判方向（`assistant/tools.py` 的 `judged_direction`、`_mrerp_direction`）与推送准备（`push/application/service.py`）
也用工作空间税号作方向锚点，但它们另有账套目录税号兜底，属于推送方向判定，本批未改，记作同类遗留（见第 8 节）。

**改后**：新模块 `ocr/execution/own_company.of(batch)`：批次记的连接 + 账套 → 钩子 `cowork_ocr_own_company` →
`companies.tasks.own_identity`（同待处理 / 月结的归属口径 `company_of`，归到唯一一家公司主档）→ 公司主档的税号与法定名称（没有法定名称用显示名）。
公司主档没有税号的照样以它为准（不拿事务所税号顶）。没选账套或归不到唯一一家时兜底用工作空间（站点名默认值不当名称）。规则 1 的本方名称用同一来源。
ocr 域不导入 companies（走钩子，同推送取公司规则的做法）。一家公司一个主档税号，分店共用税号，都算本公司。

**测试**：`tests/test_ocr_printed_parties.py::CoworkOwnCompany`——事务所型（工作空间税号空 / 是事务所的）下取到客户公司税号；
公司无税号不被事务所顶替；没选账套 / 归不到时兜底；客户公司采购油票（买方税号印在别处）判完整税票，改前判简易税票；销售票本方名称用主档。

**回放影响（单列）**：同一份存档读法，本分支代码分别「不带本公司税号」（= 事务所型、工作空间税号空）与「带每份票所属公司的税号」
（Express 清单 `编号 → 税号`，金标按公司简称对到唯一税号，427 份有税号）跑 test、ex 两组，逐格比：

| 组 / 产品 | 份数 | 有变化 | 变化内容 |
|---|---|---|---|
| 金标 test / Cowork、ERP | 215 / 215 | 1 / 1 | 水费单 1 份 `tax_invoice` → `simplified_tax_invoice`（金标买方未印） |
| Express ex / Cowork | 250 | 11 | 13 张票 `tax_invoice` → `simplified_tax_invoice`（电费 3、水费 6、电子 / 扫描税票 4，都是模型归成「收据兼税票」、票上没印买方税号）；其中 3 张没印税额的按简易税票拆出含税税额（税前 / 税额变、合计不变）；1 份买方税号读错 1 位纠正成本公司税号 |
| Express ex / ERP | 237 | 11 | 同上 13 张票种；1 份买方税号纠正 |

- 能对上 Express 实账的 5 张（水费 4、税票 1）当时都按「不抵进项、税额 0」入账，与改判后的简易税票一致；其余 8 张对不上实账、无证据。没有改判与实账相反的。
- 这些就是 12-03 规则「本公司税号已知、票上哪里都没有它 → 简易税票」对事务所型租户开始生效的结果；水电费单不印买方税号是常态，
  若用户要水电费单照抵进项，要另定口径（列入第 8 节待定）。

### 5c. 主会话 12-14 答复后并入本批（`367d8a113`、`9a3126140`）

口径（主会话）：选择器的公司 / 账套、已给的上下文是权威输入，能确定公司的都用公司；只有真的没有任何公司线索（LINE「仅识别」且没选目标）
才用工作空间。水电费单不单独定口径（票上没印买方税号按简易税票、不抵进项，法定口径）。推送准备、CC 对话判方向、ERP 销售识别一并改。

**一处定义**：`pearnly_cowork/access/own_company.py`（`of` / `tax`）：给了的公司主档 → 连接 + 账套归到的唯一一家公司 → 工作空间；
公司主档由钩子 `cowork_own_company` → `companies.tasks.own_identity(company, connection, account_set)` 提供（ocr / push / assistant 不导入 companies）。

| 用到的地方 | 改法 |
|---|---|
| 识别（`ocr/execution/workflow`） | `own_company.of(工作空间, company=批次.company, connection=批次.target_connection, account_set=批次.target_account_set)` |
| 识别批次 `Cowork OCR Batch` | 新字段 `company`（Data，隐藏只读，原生迁移）；`ocr.execution.service.submit(..., company=)`，给了才进请求指纹 |
| CC 对话工具识别（`assistant/tools.recognize_attachments`） | 在对话里、没给公司时记本对话所在的公司（`_filed_company`，会话表的 project） |
| CC 代录 / 引导卡交文件（`assistant/operator_source.intake`） | 记这家公司 |
| 文件夹 / 定时任务（`folder_intake/pump`） | 记规则上的公司（跟随公司当年账套、没写账套号的也有） |
| LINE（`line/intake`） | 不变：选了推送目标按账套归公司；「仅识别」没选目标用工作空间 |
| 推送准备（`push/application/service`：Express 准备、要人选的项、MR.ERP 准备） | `_own_tax`：这份账套所属公司的税号，归不到用工作空间的；照旧锁工作空间行；冻结目标多记 `own_tax_basis: company` |
| 推送派发核对（`push/native/service`） | 准备时冻结 `own_tax_basis: company` 与 `own_company`（公司主档编号，归不到为空）；派发核对按冻结的公司编号直接读主档税号再核（不读账套目录，不受领单时身份影响），编号为空或上线前准备、没带这两键的照旧按工作空间税号核（在途单不被误拒）（`e8a155cf3`） |
| CC 对话判方向（`assistant/tools.direction_anchors`、`_mrerp_direction`） | 本方税号改用同一来源 |
| ERP 销售识别（`sales/recognition.recognise`） | 补传 `ERP Company` 的税号与名称（同采购）；ERP 销售的识别结果不带卖方名称（卖方是本公司、显示取主档），本方名称规整对它没有可改的字段 |

**回放影响（单列，同一份存档读法，本分支代码，不带本公司税号 vs 带每份票所属公司税号）**

- 推送判方向（`resolve_account_direction`，账套目录税号不给，只看本方税号）：test 96 张票中原来判不出 → 进项 38、销项 24，余 34 仍判不出；
  ex 152 张票中判不出 → 进项 63、销项 25，余 64 仍判不出；**没有一张从一个方向翻成另一个方向**。ex 组判出方向、能对上 Express 实账的 38 张**全部与实账方向一致**，
  另 50 张对不上实账。（实际推送时还有账套目录税号作第二锚点，改前判不出的有一部分已由它判出。）
- ERP 销售识别（同一份读法按销售转换）：票种 `tax_invoice` → `simplified_tax_invoice` 14 张（同 5b 的 13 张 + 金标水费单 1 张，都是收据兼税票、票上没印买方税号），
  买方税号读错 1 位纠正成本公司税号 1 份（ex 6901169）；其余字段不变。
- 13 张水电费 / 税票改判简易税票（主会话确认按法定口径）：依据是票上没印买方税号；能对上 Express 实账的 5 张当时都按「不抵进项、税额 0」入账。

**测试**：`tests/test_ocr_printed_parties.py::CoworkOwnCompany`（7 例）：账套所属公司；给了的公司优先（没选账套也按它）；公司无税号不被事务所顶替；
没有任何公司线索才用工作空间；各调用方都走同一来源（源码守卫，含 ERP 销售）；事务所工作空间下客户公司销售票判销项、采购票判进项（改前判不出）；
客户公司采购油票判完整税票、销售票本方名称用主档。已有测试的桩随新参数补齐（`test_cowork_companies`、`test_cowork_intake_target`、
`test_cowork_express_dispatch`、`test_cowork_assistant_tools`、`test_cc_conversation_ledger_cowork`）。

### 5d. 真实文件按线上同一条路重读（主会话 12-14：识别测试花钱不设上限）

做法：甲骨文 gate 容器，本分支代码，6QAA 评测密钥直连（同一份转正、渲染、提示词、分级、收尾补读），Cowork 存档前最后一步 + ERP 采购同一读法；
带这张票所属公司的税号与名称（gate 新参数 `--own-name`）。原件只放甲骨文临时目录，跑完已删；结果只在 `runs-prod/cases-real1214*.jsonl`，不进仓库。

| 原件 | 读出 | 结果 | 花费 |
|---|---|---|---|
| 25 页销售发票（12-14 线上那份） | 25 张 | 卖方名 25 张同一主档名称；买方分店 25 张 `00000`；票种 25 张完整税票；明细判定 25 张通过（空行那页去掉空行后 1 行、对上税前额） | $0.0209 + 复读 $0.0202 |
| 70 页油票（同日油票实测那份，事务所型的客户公司票） | 98 张（原件 176 张，分段读漏页另由 fix-ocr-segments 修） | 98 张：买方税号 = 本公司、买方名称 = 主档名称、完整税票、卖方分店 `02161` 买方 `00000`、明细判定通过；Cowork 与 ERP 采购一致 | $2.1720 |

- **实测查出一处并当批修了**（`0a30ed002`）：模型把空行的折扣率写成 `0.00%`，带百分号转不成数字，空行判定没认出（第一次重读第 13 页仍是 2 行）。
  判 0 时先去掉 `%`、`฿`、千分位和空白；补了用例。修后复读：25 张明细都是 1 行。549 份回放重跑（`r1214new2`）与修前逐格相同（语料里没有这种空行），「原来对、改后错」仍为 0。
- 修后全闸门 exit=0、候选离线 LANE EXIT 0（`0a30ed002`）；这次只改纯函数与闸门脚本，Flows 未重跑（上一轮 39 + 10 格通过）。
- 合计花费 $2.2131，已记台账 `~/pearnly-devtools/test-window/round12/ocr-spend.md`。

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
| 追加项（本公司按上传所属公司，`979113aa0`）：全闸门 / 候选离线 | 全闸门 exit=0（`OPR-gate-979113a.log`）；候选离线 LANE EXIT 0（`OPR-cand-979113a.log`） |
| 受影响 Flows（`9a3126140`，自己的回归实验室 `pearnly-opr-lab`，`--changed` 20 个流程 39 格） | **39 格全部通过**（`~/pearnly-devtools/opr-flows.json`），实验栈已删；之后 `e8a155cf3` 改了推送冻结与派发核对，推送相关 7 个流程（office-writer、writer-at-claim、express.warehouse、remembered-group-direct、operator.agreed、operator.rehand、dialog-choice）重跑见下行 |
| 推送相关 7 个流程重跑（`f2dce2782`） | 10 格全部通过（`~/pearnly-devtools/opr-flows2.json`），实验栈已删 |
| 本公司来源这一轮：全闸门 / 候选离线（`f2dce2782`） | 全闸门 exit=0（`OPR-gate-f2dce2782.log`；上一轮查出的产品地图存量项已登记 `21403e950`）；候选离线 LANE EXIT 0 |
| 这一轮 code-review（medium，子代理只读） | 无必须修的问题；第 1 条（按账套归公司每次清缓存重读目录、逐张调用变慢）已修：同一请求内按人 + 连接 + 账套缓存；其余记为已知：推送按账套归不到公司时不看识别批次记的公司（同改前，退回工作空间）；上线前后同一请求号带 / 不带公司的重复提交会被判参数不同（文件夹条目会记失败，CC 会取回原批次）；冻结目标多两键，跨上线重放同一推送请求号会判冲突（同跨天的既有行为） |

需要从真实入口补验（「没测到」不带着合入）：

| 入口 | 怎么验 | 状态 |
|---|---|---|
| Cowork 录入工作台上传（销售票，本公司做卖方） | 测试租户上传一份同抬头多页销售票，看卖方名、买方分店、明细；推 Express T 账套读回 | 没测到（要测试机 / 实验栈，等主会话排） |
| Cowork LINE 上传 | 同上一张走 LINE | 没测到 |
| ERP 采购上传（本公司做买方） | testerp 上传一张采购票，看买方名、卖方分店 | 没测到 |
| ERP 销售上传（买方分店印文字） | testerp 上传 | 没测到 |
| 线上那张空行单重新推送 | 部署后在原租户点推送 | 部署后 |
| Cowork 事务所型租户：客户公司采购油票 | 见下「补验步骤 A」 | 没测到（排在拼车补验用完 testcowork 之后，实测窗口执行） |
| Cowork 「仅识别」上传 | 见下「补验步骤 B」 | 没测到（同上） |

**补验步骤 A（事务所型租户、客户公司采购油票）**
1. testcowork 工作空间的税号临时清空（或填一个别家的测试税号）；记下原值，测完改回。
2. 公司页里选一家有 Express 测试账套的客户公司（主档有税号），在录入工作台「新建录入」选这家公司的账套、方向采购，上传一张油票
   （买方税号印在票面但不在买方栏，或买方栏印了本公司税号）。
3. 预期：识别记录票种 = 完整税票，买方税号 = 这家公司主档税号；推送预检判进项、抵进项（进项税额 = 票面税额）；推进测试 T 账套后读回进项税登记有这一张。
4. 同一张在 CC 对话（挂这家公司）里不选账套「仅识别」再传一次：票种同样是完整税票（按对话所在的公司）。
5. 改前对照：同一票在改前版本会判简易税票、不抵进项（回放 `tests/test_ocr_printed_parties.py::CoworkOwnCompany` 同口径）。

**补验步骤 B（没有任何公司线索的「仅识别」）**
1. LINE 发一张采购票，选「仅识别」、不选推送目标。
2. 预期：识别照常完成，本公司按工作空间（工作空间税号为空时不补买方税号；票上没印买方税号的收据兼税票判完整税票或按含税标记，同改前）；卡片与改前一致，不报错。
3. 再从 CC 对话（挂某家公司）不选账套上传同一张：本公司按对话所在的公司（与第 1 步对比买方税号 / 票种的差别即为这条规则生效）。

## 8. 待定与同类遗留

- 已定（主会话 12-14）：没选账套时按 CC 对话 / 引导所在的公司、文件夹 / 定时任务规则的公司，只有 LINE「仅识别」且没选目标用工作空间；
  水电费单不单独定口径；推送准备、CC 判方向、ERP 销售识别并入本批（见 5c）。
- 本批没覆盖的：网页录入工作台的「新建录入」接口不另收公司参数（它选账套，按账套归公司）；派发核对按公司重算的分支只有源码守卫，
  没有专门的离线用例（派发测试桩复杂，靠流程与补验覆盖）。

## 补：分店原文另存（12-14 晚，第三车转来的待核）

- 问题：对方档记号约定（party-file-choice）要求票面分店原文单独出 `buyer_branch_text` / `seller_branch_text`、原样不归一、不进备注；本分支原先把文字分店并进 `notes`，号码分店归一后原文丢失。
- 改法：`printed_parties.settle` 每张单另存两边分店原文（只去首尾空白；识别已给原文时不覆盖），分店号字段语义不变；不再往 `notes` 并文字。Cowork 字段模型 `ThaiInvoice` 与 `claude.invoice` 带上这两栏；ERP `to_raw` 的读取在 party-file-choice 分支，合并后直接取到。
- 验证：生产镜像离线跑 `test_ocr_printed_parties`、`test_claude_ocr_products`、`test_cowork_direct_upload`、`test_cowork_ocr_replay`、`test_claude_ocr_rules` 全过；架构、i18n --strict、文案、影响检查 exit 0。只多一栏原文、分店号与推送值不变，回放结论不受影响，未重跑全闸门 / 候选。
