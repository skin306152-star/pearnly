# 按影响面验证

一份结果只证明它实际覆盖的代码、环境和场景。没有新修改、失败或新证据，不扩大或重复验证。既有有效强制检查仍需完成；本规范不把未接入的工具称作自动闸门。

各阶段跑几次见 AGENTS.md“验证与审查”的检查上限：施工中只跑直接相关的，申请合入前全闸门与要求的整套检查各一次；迁移、权限与隔离、金额与写账、并发与幂等、难复现的缺陷不受此限。

## 选择矩阵

| 改动 | 最低需要的验证 | 何时扩大 |
| --- | --- | --- |
| 文档、AGENTS、模板 | diff、链接、命令/路径存在性、规范冲突 | 增加了脚本或执行配置时，验证其真实调用 |
| Python 纯逻辑 | 适用配置的语法/静态检查，受影响成功与失败用例 | 引入 Site、数据库、缓存或外部 I/O 时进入对应层 |
| Frappe 接口、权限、共享 core | 隔离 Site 内行为；未登录、无权、跨租户拒绝；受影响调用方 | 共享身份/会话改变时覆盖相关产品入口，至少包含已跑通 DMS 链路 |
| DocType、fixtures、patches、安装 hooks | 新 Site 安装、已有测试 Site 升级、重复 migrate、数据/用户设置保留 | 有数据风险时做新鲜备份及独立 Site 恢复验证 |
| Vue 页面、交互、接口字段 | 前端 build、翻译检查、受影响入口的浏览器操作和服务端回读 | 手机布局、语言或 LINE 行为改变时增加相应设备/语言验证 |
| LINE / DMS 状态流转、队列、提交 | 定向链路、重复事件、nonce、并发/幂等、权限、失败与重试状态 | 需要外部效果时在已有明确授权下真连并回读结果 |
| 任何旧功能迁移 | 开工与交付前旧生产版本回读、源码映射、行为及依赖增量核对 | 线上相关行为变化时同步增量并复验；见 [线上基准](migration-baseline.md) |
| Compose、镜像、底座依赖 | 配置解析、锁定版本/架构核对；受影响启动与持久化 | 底座升级加入安装、迁移、恢复及 DMS 关键回归 |
| 检查脚本、CI | 语法、正常路径和关键拒绝路径，核实作用范围 | 不为每行配置写一份镜像测试，不触发业务全量作为默认 |
| 界面文案（术语表、CC 网页 `i18n.ts` / TSX、CC 桌面版 `i18n.py`、Keycloak 主题、页面与邮件模板） | `python3 scripts/check-copy.py`（相对 merge-base 的新增 / 改动文案与新代码里的写死、拼接；改已有文案先给用户看并登记），交付时附 `--report` 清单给用户和测试窗口；见 [界面文案](interface-copy.md) | 改了闸门本身或词表时跑 `python3 tests/test_check_copy.py`；整改存量用 `--audit` 出报告 |
| 发票识别读法（模型版本、提示词、读法、识别后确定性规则） | 两批金标同口径评测四项指标不退、小票买方与票种两项为 0（每份 3 遍）、测试租户并发压测（3 租户 × 10 人）速度不退；见 [识别改动上线闸门](#识别改动上线闸门) | 一次只改一个变量；成本变化先报告再上线 |
| 改到登记的共用件（`scripts/impact/shared-parts.toml`：扫码 / 相机、上传、LINE 共用流程与三个点、公司切换 / 选择框、页面注册与侧栏、权限钩子、CC 设置页与心跳、`cc_desktop` 通道、写账规则、按码找商品、下载等） | `python3 scripts/check-impact.py` 出影响清单，清单里**每个入口**按「通过 / 不通过 / 没测到（原因）」记进任务记录；见 [共用件连带回归闸门](#共用件连带回归闸门) | 上线后对线上测试租户跑只读冒烟子集 |
| 新增 / 删除 / 改动用户能碰到的入口（页面、页头按钮、LINE 菜单 / 按钮 / 卡片 / 消息、CC 工具、代录钩子、CC 视图与外壳动作），或代码新读一个 `pearnly_*` 站点配置键 | `python3 scripts/check-product-map.py`：同一提交里登记进 `scripts/impact/product-map/`、每端写测试；影响清单里的流程照跑、上线必验行部署后逐租户核；见 [产品地图](#产品地图) | 只能真机的行进本批真机单 |
| 验收场景与登记（`tests/acceptance/`、`scripts/acceptance/`、地图行的验收属性） | `python3 scripts/check-acceptance.py`；改到场景的 `covers` 文件后，这条场景的证据自动过期，要重跑并登记；见 [验收测试标准](acceptance-testing.md) | 真环境运行的时间与费用先报主会话；动测试机、手机、测试账套先拿占用锁 |
| 需要在真实环境确认的改动 | 在 [Windows 测试环境](test-environment.md) 用**同一镜像 digest** 起环境，并用测试租户走一遍受影响路径 | 涉及电话/手机、真实 LINE 消息、第三方落单时，要在切换状态下做真机验收并单独记录 |

流程用例在哪跑（11-16）：推集成分支即在 GitHub 标准机器上分份跑受影响的（`.github/workflows/flows.yml`），其他分支 12-23 起手动触发（[推送后跑哪些检查](workflow.md#推送后跑哪些检查)），发布提交上的全套 `gh workflow run flows.yml --ref <发布标记> -f scope=all`；本机实验室是后备，回写同一个 `pearnly/flows`。每个分支推送另有「Candidate checks on the production image」（生产镜像挂本提交源码，12-20 起跑 `ci-candidate-checks.sh parallel`：离线 + DMS flow lab + DMS snapshot lab 三车道并行，与生产构建同一套；本机 `CANDIDATE_APPS=1 bash scripts/ci-candidate-checks.sh parallel`）。见 [流程用例](../../tests/flows/README.md)。

发布日怎么跑流程用例（11-15）：集成头未冻结时只跑受影响的（`run.py --changed --base <上一个头>`），头冻结后在发布提交上只跑一次
`run.py --all --post-status`，不在未冻结的头上跑 `--all`；全套不带 `--post-status` 的结果不登记、部署闸不认（`run.py` 开跑前与结束时各提醒一次）。
细则见 [流程](workflow.md#6-发布与收尾)。
`--changed` 选的流程是两套规则的并集（11-16）：① 登记表的 `covers` 和流程自己引用到的脚本；② 产品地图按连带算出的「要跑的流程」，相对同一分叉点，
也就是 `check-product-map.py` 影响清单里那一行。② 会把改到页面调用的接口函数、共用件、配置键的流程也选上。原来只算 ①，集成分支漏了 22 条、
第二列车漏了 13 条，都靠人工对照补跑。补跑范围（`--rerun-failed`）和部署闸认范围用的是同一个函数，不再要人工对照影响清单。

部署前的流程用例全套（`pearnly/flows`，见 [流程用例](../../tests/flows/README.md)）可以**沿用**（主会话 10-30）：发布标记所指的提交没有全套时，
`scripts/production/deploy.sh` 沿首父链找最近一次全套，那次之后改到的文件全部不在产品路径里就沿用（`scripts/production/flows_inherit.py`，
打印沿用哪个提交和之后改了哪些文件）。产品路径命中任一就照旧拦、要全套：`apps/`、`frontend/`、`companion/`、`infrastructure/`、`tests/flows/`、
`scripts/flows/`、依赖与锁文件（`requirements*`、`*.lock`、`package*.json`、`pyproject.toml`、`Dockerfile*`）；只改文档、`scripts/sample-verify-*`、
`scripts/check-*`、`scripts/production/`、其他测试的可沿用，构建里的候选车道仍会把它们跑一遍。没有绕过开关。

## 发版关卡与发版预检

12-20 一天连出三次「关卡只在发版那一刻才跑」：CC 发版矩阵 0/127（companion 源码改了 39 个提交，结果全部作废）、生产构建专属的 DMS 两条车道红、部署闸要全套流程。治法是一份清单加两道机器检查：

- **清单**：`scripts/release-gates.json` 登记部署服务端（build-production / stage-production / `deploy.sh` / 服务器 `deploy-run.sh`）与发 CC 正式版（companion-release）路径上的每一步、每个函数，是关卡还是搬运 / 发布；每个关卡写合入前在哪跑，或为什么只能发版时跑，以及怎么补、要多久、要什么。
- **对账**（Development checks 每次推送跑）：`python3 scripts/check-release-gates.py` 从这几份文件本身解析步骤、函数、车道与调用的脚本，和清单逐项对；新加发版步骤没登记、合入前写的步骤不存在、发版时跑的车道或脚本合入前没有地方跑，都红。原则：**凡是发版时会跑的测试，合入前至少有一处会跑**；做不到的（矩阵、连生产的核对、上线后 e2e）逐项写原因，由预检报出来。
- **预检**（申请合入集成分支 / 打发布标记之前）：`python3 scripts/release-preflight.py --ref <提交> [--products server,companion]`，逐项判「已满足 / 未满足 / 可沿用 / 只能发版时才知道 / 查不到」，退出码 0 可发、1 有未满足、3 有查不到。`--as-of <UTC 时间>` 只认那以前的结果，用来回放。
- **带着已知限制不许发版**（12-24）：合入时留着一条已知限制、要由另一件收掉的，在 `scripts/release-blockers.json` 的 `blockers` 里登一条（`name` 短名、`summary` 一句话说明、`registered` 登记日期、`cleared_by` 由哪一件收掉）。预检读被判提交里的这一份，还有一条就「未满足」并逐条列出；收掉它的那一件在自己的提交里把条目整条删掉（没有「已收」标记，空表也要留着文件）。只挡发版预检，不挡分支检查与合入；Development checks 只核格式。
- **一步红、后面照跑**（12-23）：文案点头、验收证据、产品地图真机记录这三步红了要等人或真机才能消，放在 Development checks 最后，彼此与前面有红时都照跑，整项仍判失败；以前产品地图一红，后面约 20 步全跳过，集成分支带着已知欠的记录推送时看不全。其余步骤照旧：前面红了就停在那里。
- **欠账当场可见**：Development checks 每次推送跑 `release-preflight.py --debt`，CC 发版矩阵的结果不属于当前 `companion/src` 源码树时出警告并写进运行摘要（「N/127 格作数，之后改了 M 个提交」）。仓库变量 `RELEASE_MATRIX_POLICY`：`debt`（默认，主会话 12-20 定：合入即欠账、发版前补）或 `block:<N>`（改了超过 N 个提交还没补矩阵就拦合入；保留可切换，不启用）。
- **新服务端 + 线上旧版 CC**：`tests/test_companion_contract.py` 只拿仓库里当前的 companion 比；`python3 scripts/check-cc-version-skew.py` 另拿线上正式版（`scripts/release-live-cc.json` 登记的发版提交，`--web` 再对 latest.json）的 `payload_contract` 比本提交服务端 `apps/` 里每个 `*PAYLOAD_VERSION` 常量与引导键，线上版不认的逐个列出（常量、盖在哪、是不是上一个发布标记之后新加的）。分支检查只报告，预检里没登记处置的算「未满足」。只能静态看「会盖哪些版本」，哪些落在默认路径由盖版本处的条件判断。
- **直写与 Express 原生逐栏比**：改了 CC 直写写法，`python3 scripts/express-native-parity.py check` 拿语料里人录的单逐栏比（本机全闸门真跑，约 1 分 40 秒；
  GitHub 没有语料，那一步显示为跳过并出警告「NOT RUN」，不是通过）。允许不同的逐格登记在 `companion/express_native_differences.json`，写明原因、会计看到什么、
  证据档、谁定的；「既有写法」不算原因。见 [说明](../work/2026-12-23-cc-native-parity-check.md)。

格式按各 App 的 `pyproject.toml` 和已有配置；不要跨仓复制 Ruff 版本后批量改写全部文件。存量问题记清基线和影响，新增回归必须处理，不能假借存量问题忽略本次失败。

## 现有入口

### 静态与前端

在工作树根目录运行：

```bash
git diff --check
git diff --cached --check
python3 scripts/i18n-build.py --check
python3 scripts/check-i18n.py --strict
python3 scripts/check-frontend-i18n.py --strict
python3 scripts/check-copy.py
npm --prefix frontend run build
```

CC 对话页（`frontend/assistant`）改界面时另跑 `python3 scripts/check-frontend-tokens.py`（组件里不许写死颜色、圆角、阴影，只引用 `globals.css` 的变量，见 [ccs](ccs.md)）。

按矩阵选择命令；上面的翻译检查不会改语言包。首次安装或锁文件变化时用 `npm --prefix frontend ci`。`build` 自带 `vue-tsc --noEmit`，只查类型可单独用 `npm --prefix frontend run typecheck`。

构建输出在 `apps/pearnly_core/pearnly_core/public/pearnly-app/`，是被忽略的生成目录。正式构建需确保镜像包含对应版本的产物；不能把旧仓的 `static/dist` 提交规则搬过来。前端开发入口见 [前端说明](../../frontend/README.md)。

App 下虽然有 `.pre-commit-config.yaml`，但它们不是根级统一检查；根级只有 `.githooks` 的共享钩子（提交时跑架构检查与界面文案闸门并禁止在 `main` 上提交，推送 `main` 时要求快进且 CI 已通过，推送任何分支时逐提交跑公开扫描）。整合后的主线已有手动镜像构建/投递工作流，这与统一 PR 检查不同。不能认为进入 App 目录就会自动检查整个单仓，也不要未经核对运行带 `--fix` 的全仓钩子。

### Frappe 与 DMS

新增框架集成测试优先放在所属 App 的 `test_*.py` 中，使用锁定版本的 Frappe 测试机制；在已配置开发依赖的隔离 bench 内用 `bench --site <测试站点> run-tests --module <真实测试模块>` 选择范围。占位符不是现成模块，不能记录成已执行。[官方测试文档](https://docs.frappe.io/framework/user/en/testing)

迁移中的既有 sample 脚本继续保留，不为统一目录一次性重写。以下是选用索引，不是自动执行列表：

| 影响范围 | 本仓入口 | 执行前提 / 证据边界 |
| --- | --- | --- |
| DMS 客户端纯逻辑 | `scripts/sample-verify-dms-client.sh <组>` | 假 transport、不连外部；包装器仍使用指定容器及其中安装的代码 |
| 订车提交登记 | `scripts/sample-verify-dms-booking-attempt.sh <组> <测试Site>` | 真实 Site 会话和 Redis；会改本地测试状态 |
| LINE 入口路由 | `scripts/sample-verify-dms-entry-e2e.sh <组> <测试Site>` | 出口和两处入队均替换，真实本地会话；不是 LINE 真机 E2E |
| 网页编辑器 API/票据 | `scripts/sample-verify-dms-edit-browser.sh <组> <测试Site> <端口>` | 本地 Site 与 HTTP 断言；已有脚本假定该测试站点未配置 LIFF |
| 编辑器页面 | `scripts/sample-verify-dms-edit-page.sh <组> <测试Site> <端口>` | 先读脚本，核对真实 DMS 主档读取、测试草稿及消息出口；不默认离线 |
| 查询/其他 DMS 模块 | `scripts/sample-verify-dms-*.sh` 中对应单项 | 先读选中脚本和被调用代码，逐项确认副作用；禁止 glob 批量运行 |

测试前必须确认容器运行或挂载的是本次工作树的代码；脚本从本树送进容器，不代表容器中的 App 也来自本树。记录镜像 ID、挂载来源及 Site。多个脚本共用 `/tmp/dmscheck`，未经隔离不要并行覆盖同名脚本或争用同一测试账号。

新建或修改验证脚本时明确标出：使用的环境、数据修改、外部调用、退出条件、清理范围。异常、缺依赖、未跑到断言都应失败；不能只打印 `PASS`，也不能只见 `RESULT` 就忽略后续错误。

### 运行配置

`bash scripts/stack.sh config --quiet` 用于配置解析，`bash scripts/stack.sh ps` 查看样板服务。完整 `config` 和容器环境可能包含凭据，不作为未脱敏的提交或聊天证据。

`scripts/dev-reload.sh <组> --sites <测试Site>` 会清缓存并重启运行组；即使指定 Site，同组服务重启仍影响其他 Site。结构变化才用 `--migrate`，先准备数据保护；默认不执行 `all --migrate`。

### 识别评测的花费上限（12-22）

评测与线上共用一把 Anthropic 密钥的余额。12-22 一个窗口评测约 73 美元，余额用完，线上识别跟着停。「测试费不设上限」是说不为省钱缩样本，不是可以跑空余额。

- **开跑前**：估一下这轮要花多少。加上当天已花的会超过当日上限（默认 20 美元，所有窗口合计）时，先请用户在控制台看余额、同意后才加 `--day-cap`。
  没有接口能查余额，脚本只会先发一次最小请求确认此刻能用。
- **跑的时候**：`gate.py` 每次调用前核 `--cap`（单次）与 `--day-cap`（当日，记在 `runs-prod/spend-<日期>.jsonl`），到了就停；报余额不足整轮立刻停，要马上告诉用户。
  停下后同一条命令重跑会接着来。
- **本机直连的脚本**同样要用 `scripts/claude-ocr/eval_guard.py` 的 `preflight` 与 `Meter`；本机与甲骨文各记各的文件，当日合计要自己加上另一边的。

## 识别改动上线闸门

用户 2026-10-02 定：生产上的识别**模型版本、提示词、读法冻结**。任何改动（换模型、改提示词、改读法、加识别后的确定性规则）
都要先过下面两道闸才能上线，**一次只改一个变量**；没过的不合入、不部署。

**闸 ①：两批金标同口径评测**（约 660 张票，扫描件、照片、电子 PDF 都有，采购与销售都有）

- 金标与样本只在生产机：`/root/pearnly-corpus/06-录入推送/金标.tsv`（287 份）、`金标扩充.tsv`（646 份），对应样本
  `样本-发票300.tsv`、`样本-金标扩充.tsv`。语料不出生产机、不进仓库；结果放 `/tmp/pearnly-eval/<轮次>/`。
- 工具 `scripts/eval-invoices.py`，在生产机一次性容器里跑（用法见文件头）：
  - 改模型 / 提示词 / 读法：识别窗口出一个 0% 流量的带标签修订版，测试租户临时指向它，`run` 按真实入口提交两批里受影响的形态，
    跑完无论成败改回主地址并回读。会真实识别、按页计费，费用先报。
  - 识别后的确定性规则：不新增调用，在已存结果上零费用重放；需要 Vision 原文的用 `l1` 从检查点桶取回（7 天内）。
  - 打分：`python3 eval-invoices.py gold --count-missed --gold <金标> --runs <生产基线同批文件> <候选>`。
    `--count-missed` 把整份漏掉的真票和没对上的票按「全部字段错」计入分母，候选与基线同口径。
- 四项指标，和**同一批文件**的生产基线比，两批分别看、合并报：

| 指标 | 阈值 |
| --- | --- |
| 印了的读错或漏读（票面印了的字段读错或没读出） | 不升 |
| 字段总错误率（含没印却填了；漏掉的真票按全错计） | 不升 |
| 真票被拒（整份判成不是发票） | 为 0（不多于基线） |
| 非票据入账（不是票据却建了记录） | 不增 |

作废章口径（用户 2026-12-15 定）：盖了作废章的票照它本来的票种算「录」，不算非票据，作废由会计在 Express 原生作废、MR.ERP 删除。
Claude 路线评测目录的金标里还标着旧口径的 4 份（6901892、6901893、6901895、6901896），打分时按「录」算、字段不计；
Express 组 6901915（8 张作废税票，账上已清 0）字段不计入读错率。见甲骨文 `corpus/gold/RULES.md` 末节与 `docs/work/2026-12-15-ocr-void-stamp.md` 第 7 节。

评测噪声约每 2000 格 ±4 处（同一读法连跑两轮也会有新错与改对互抵）。按批次是否改了读法分开跑、分开判（用户 2026-10-02 定，省测试费）：

- **改了读法的批次**（模型、提示词、读法逻辑、识别后改值的后处理）：照旧两批金标**全量**，四项照表严格判。
- **没改读法的批次**（提速、稳定性、派发、存储、基础设施，读法代码与提示词未动）：只跑**固定小样本**，再加零费用重放：
  - 小样本清单固定为生产机 `/root/pearnly-corpus/06-录入推送/样本-闸1小样本.tsv`（79 份、97 页），由
    `eval-invoices.py subset` 按 方向 × 形态 × 是否票据 分层、层内按编号 sha1 排序取出，每轮都用同一份，不重新抽。
    分层页数：采购 扫描 18 / 照片 18 / 电子 12，销售 扫描 8 / 照片 8 / 电子 13，非票据 扫描 8 / 照片 8 / 电子 4。
  - 跑（生产机 `/tmp/pearnly-eval/`）：`SUBSET=<清单> bash evalpair.sh <标签地址> <轮次> 扫描PDF,照片,电子PDF`（只提交清单里的文件）；
    打分：`eval-invoices.py gold --count-missed --subset <清单> --gold <金标> --runs <上一轮> <本轮>`（上一轮全量结果按同一清单截取，零费用）。
  - 零费用重放：本批若动了站点侧识别后的代码路径，用本批代码在上一轮存的结果与 Vision 原文（`l1`）上重放，字段应逐格相同。
  - 小样本噪声比全量大（约 620 格；batch2 → batch3 同读法两轮：印了的读错 +2、字段总错 +6）。**超出下面任一条才补跑全量**，否则按过关：
    印了的读错多于 +3 格；字段总错多于 +8 格；漏掉的真票或整份漏掉增加；真票被拒（打不开以外的整份判非票据）增加；
    非票据入账多于 +2 份；降级 / 换入口等兜底路径明显增多。阈值随后续同读法轮次的实测再校准。
  - 全量判法（同读法批次）：「字段总错误率」允许在噪声带内（每 2000 格 ±4，按格数等比放大），要写明逐格新错 / 改对数与分布；
    「印了的读错或漏读」不升、「真票被拒」为 0 照旧严格。2026-10-02 首次按此判（`docs/work/2026-10-02-release-batch-next.md`）。
- 压测同样省费用：发票识别用回放（`scripts/ocr-replay.py` 开 `pearnly_ocr_replay`，交回以前的真结果、不调谷歌、识别费 0；
  只认 `testcowork` / `testerp` / `testdms` 系列站点，`check-architecture.py` 拦误开；原件池与回放库留在生产机），对账从 15 套减到 5 套。

**闸 ①b：小票 / 油票买方与票种（门槛 0，每份读 3 遍）**（主会话 12-03 定，所有识别改动都要过）

旧评测只评字段、不评票种，语料里也没有「买方块不带标签、一页拼多张」的热敏油票，12-03 用户录视频时漏读买方、完整税票被判成简易税票才暴露。

- 样本只在甲骨文语料：`corpus/cases/fb-*`（视频窗口做的虚构油票：无标签买方块单张 / 一页 3 张、字淡、带标签买方栏、真简易税票、一页混放）
  与用户的 3 份原件（`fuel*`）；答案与本公司税号在 `corpus/fuel-buyer/answers.json`、`own.json`（含真实客户税号，不进仓库）。
- 跑：`GATE_DIRECT_KEY_FILE=<评测密钥> bash scripts/claude-ocr/run-gate.sh invoices --set cases --ids <fb-* 与 fuel*> --name <轮次>N
  --own-tax /corpus/fuel-buyer/own.json --cap 0.5`，N = 1、2、3 各一遍（漏读是概率性的，读一遍看不出）。约 0.1 美元一遍。
- 打分：`python3 scripts/claude-ocr/score_slip_buyer.py corpus/fuel-buyer/answers.json runs-prod/cases-<轮次>{1,2,3}-cowork.jsonl`。
  两项门槛都是 0，三遍每遍都要过：**印了买方却没读到**；**产品判的票种错**（完整税票 / 简易税票，看 Cowork 存下的票种，
  即识别读法加「本公司税号判买方」规则之后的结果）。漏票另报，也要为 0。
- 结果（或写明谁定、哪天、原话、范围的豁免）登记在 `scripts/release-ocr-evals.json`，绑定识别代码指纹，发版预检按它判。

**闸 ②：测试租户并发压测（3 租户 × 10 人同时上传）**：速度不退（排队、单页耗时、整份完成时间），在测试租户上跑。
现阶段目标是 3 个租户各 10 人同时用不排队（用户 2026-10-07：「100 人压测不要做了，太大了」）；扩容验收另按 [生产容量](production-capacity.md)。
结果或豁免同样登记在 `scripts/release-ocr-evals.json`。

**每批上线附前后对比表**：错误率（上面四项，按 方向 × 形态 分档）、速度（单页 p50 / p95、整份完成时间）、每页成本
（按实测 token 与调用次数，列今年价与 2027 价）。表放进本批任务记录，部署记录引用它。

## 共用件连带回归闸门

起因：改了盘点用的安卓扫码，其它入口扫码全部黑屏，没有窗口发现（2026-10）。凡改动命中登记的共用件，**先出影响清单，清单里每个入口实测通过才能合入**。

1. 登记表 `scripts/impact/shared-parts.toml`：每个共用件的路径、识别调用方的特征串、全部入口（产品、页面、怎么点、预期、自动 / 人工）。
2. `python3 scripts/check-impact.py`（CI 同名步骤）读相对 merge-base 的 diff：
   - 列出命中的共用件和要测的入口（`--markdown` 输出贴进 `docs/work/` 任务记录）；
   - 按特征串反查全仓调用方，**有调用方没登记就失败**——新加调用方、新页面要同一提交里补登记；
   - 登记表本身的格式、入口引用、路径存在性不对也失败。
3. 实测：自动的入口用 `scripts/smoke/`（实验栈对候选源码：每页打开无 JS 报错、扫码入口有画面且读出测试码、上传走通、LINE 模拟 webhook、Express 写 C 盘读回）；
   标「人工」的入口由验收窗口按清单逐个点。扫码、相机、上传**逐入口**，不抽样。
4. 记录：每个入口一行「通过 / 不通过 / 没测到（原因）」，**不能用推断或「同一组件已测过」代替**；没测到的不能写成通过。
5. 上线后：对线上**测试租户**跑只读冒烟子集（`scripts/smoke/` 的 `--readonly`），不碰真实客户站点。
   **大数据量**：冒烟用 testerp 这种大账套跑（接了 Express 的公司主档动辄几万条：10-25 testerp 客户 7.4 万、供应商 1.76 万、商品 4.8 万）；
   页面探针量「导航开始到主区内容稳定」的打开用时，超过时限（默认 3 秒，`SMOKE_PAGE_LIMIT_MS` / 入口 `limit_ms`）算不通过。
   列表页、选择框一律服务端分页 + 服务端搜索，不许一次取全再在浏览器里排。
6. 开发窗口与验收窗口**各自独立**出清单（一个跑脚本、一个按代码与登记表自己核），对比后互相补漏；补出来的入口同一批补进登记表。
7. **机器检查不能替代人工补漏**：`check-impact.py` 只按文件核「调用方有没有登记」，一个文件服务几个入口时漏挂某个入口查不出来
   （2026-10-25 验收复核一次就补出 6 类：富菜单进 LIFF 自动开相机、物料 Excel 导入、收银台按码认商品、同步 / 写 Express / LINE 提交 / 识别回填的按码认法、CC 对话页推送）。
   登记表的完整性靠验收窗口每次独立核一遍，不能因为 CI 绿就认为清单全了。

## 产品地图

起因：11-03 两起事故（mrerp LINE 卡片「แก้ไข」404；CC 切换账号、ERP 添加公司跳登录页）出在只测过测试租户、或根本没有测试的入口上。
评估与主会话审定见 [产品地图评估](../work/2026-11-04-product-map.md)。

1. 地图 `scripts/impact/product-map/`：`erp.toml`、`cowork.toml`（二期加 DMS、控制面），一行一个用户能碰到的入口——产品、渠道、端、锚点、
   位置、用到的共用件（引用 `shared-parts.toml` 的 id）、配置依赖、测试引用、是否上线必验与探针、对照组。旁边是 `config.toml`
   （站点配置键分类：same 应一致 / shape 形状规则 / presence 只核有没有 / varies / infra）、`not_entries.toml`（发现到但不算入口，逐条写原因）、
   `untested_baseline.txt`（还没有测试的「行 id@端」，只许减少）。
2. 锚点由 `scripts/impact/product_map.py` 从代码发现：`pearnly_navigation` 的页面与页头动作、不在导航的页与报表、LINE 富菜单格 / postback 动作 /
   LIFF 链接 / 事件 / 消息类型 / www 页、`pearnly_assistant_tools` 的 CC 工具、`pearnly_express_operator` 的代录钩子、CC 视图、站点配置键。
   相机 / 扫码入口逐个成行：锚点取共用件登记表里 `desk-scan-core`、`erp-scan-dialog` 两个共用件的入口（`scan:<入口 id>`，DMS 第二期），带 `parts`，所以改到扫码共用件时规则 6 要求红 / 黄的入口补测试。
   CC 外壳动作（切换站点、添加公司……）从代码里的 `// map: <动作>[@产品]` 注释读出；CC 前端每一处页面跳转（`window.open`、`location.assign / replace / href =`）
   都要带 `// map:`，不是产品入口的在 `not_entries.toml` 登记 `ccnav:<文件>:<那一行>` 并写原因（11-04 F 块）。
3. `python3 scripts/check-product-map.py`（CI 同名步骤）四条规则：**未登记**（发现到的入口或配置键不在地图）、**已过期**（行的锚点、引用的流程 / 入口 /
   共用件 / 单测不存在）、**没有测试**（某行某端不是绿也不是真机，又不在基线；基线只许减少；上线必验的行每端有测试或有探针）——失败；
   **影响清单**（改动命中的行、要跑的流程、上线必验行、真机单、对照组缺格）只出清单。`--suggest` 给没登记的入口出草稿。
4. 「有测试」只认绿：流程用例、单测、离线入口、读码 / 消息等业务冒烟；只有打开冒烟、页面快照、人工清单的是黄，不算（主会话 11-04）。
   人工 / 真机清单只对写了 `device_only`（不能自动化的理由）与 `device`（步骤与预期）的行有效，这类行进本批真机单。
5. 出事回填：线上事故或用户发现的问题，在对应行补一条测试并写 `incidents`。
   **命中要补测试**（规则 6，主会话 11-04）：这次改动命中的「上线必验」行、声明了共用件（`parts`）的行或出过事（写了 `incidents`）的行，某端是红 / 黄就失败——同一提交给那一端补绿测试。
   管辖范围逐步扩大、不一次性全量推导：哪个窗口改到某个网页页面，就在同一提交给这一页的行补上真实的 `parts`，让它进入管辖；不让一个改动背上整页的存量。
   标了 `device_only` 的行要同一提交在 `docs/work/` 下附真机记录，固定格式、**一行一条**（表格行或列表项都行）：
   `真机记录 | <行 id> | <日期 YYYY-MM-DD> | <被测提交 SHA> | <设备> | <通过 / 不通过：原因 / 没测到：原因> | <步骤与看到的结果，可省>`。
   六栏缺一、顺序不对、结果不是这三种、不通过 / 没测到没写原因的，检查报错并指到文件和行（12-23），改对为止；待办表格、格式示例不要用「真机记录 |」开头。提到行 id 的句子、待办、别处的日期与 SHA、提交说明里的「已真机」也不算。
   **被测提交要已包含触发要求的那次改动才算数**（12-22）：分叉点以来改到这个入口（入口文件、它调用的接口函数、共用件、配置键）的提交，被测提交里都要有——
   按 git 祖先关系判，变基或逐个搬进集成分支后提交号变了、改法没变的也认；搬的时候解过冲突的不认，要重测。没写提交号、提交号在仓库里找不到的，
   按没测处理，报错里写原因。这一条只管「通过」算不算数，「不通过」见下。
   同一行有几条算数的以最新一条为准：先比日期，同一天比被测提交的先后，新的通过与不通过互相顶掉旧的；同一版在几台设备上测，有一台不通过就算不通过；
   「没测到」不顶掉测过的结果。同一天的「不通过」而被测提交在仓库里找不到、分不出先后的，按不通过算。
   **真机不通过**（12-23）：被改到的行，全部记录里最新一条是「不通过」就失败，不管有没有自动测试、是不是这次写的、测的是不是线上旧版；修好后要在真机上重测、
   补一条更新的「通过」才消，旧记录不删不改。没改到的行、入口名不在地图里的只在清单里提醒。发版预检更严：要发的头上任何入口最新一条是「不通过」就不过，
   要带着上得用户同意，把原话与日期写进 `scripts/release-gates.json` 的 `device-records` 那一关（`waivers`，只对写明的那一条记录有效）。
   最新一条是「通过」才放行；「不通过」「没测到」都不放行——只能真机的入口没测不进 main：这类改动进集成分支，由拼车窗口安排真机，做完带着记录一起进。存量不追溯，只管被改到的。
   **任务分支的本机闸门**（12-24）：从集成分支开出来的任务分支可以加 `--onto pearnly/integ-<名>`（或 `PRODUCT_MAP_ONTO`）。起点上重跑检查就有一字不差的同一条、
   本分支又没改到那个入口的真机缺口，单独列成「继承 N 条」，不让这一步红；本分支改到的入口、新写的「不通过」、真机以外的任何一类照红。**判法没有变松**：
   不加就和原来一样；在集成分支上、GitHub 上加了也不生效，所以这些缺口照样拦集成头、拦进 `main`；发版预检的口径不动。报告里写「继承 N 条、本分支新增 M 条」。
6. 白名单接口（11-04 D 块）：一期范围的 `@frappe.whitelist` 接口找不到调用方（前端、Python、CC 桌面版、站外配置、`scripts/production/`；
   测试与流程用例不算）就失败——删掉，或在 `not_entries.toml` 登记 `endpoint:<点分名>`、`kind`（dynamic 拼名调用 / compat 兼容保留 / internal / delete 待删）与原因。
   改到入口调用的那个接口函数时（11-05 起按函数算：`git diff` 行号对到 ast 顶层函数，同文件里别的函数删改不算；改到模块级代码、
   import、类、前后都在的函数的装饰器，或新建 / 删掉文件、取不到 diff，照旧按整个文件算；删掉的白名单接口只要页面还提到同模块的这个名字也算），
   调用它的入口行也进影响清单。起因：删没人调的接口时，同文件里只能真机的行被整文件命中，要求附真机记录（[记录](../work/2026-11-05-drop-dead-endpoints.md)）。调用方的认法：前端写了完整模块路径、或同一目录里有文件写了模块路径做前缀
   （`u.api = "x.purchasing.api."` + `u.call("api_post_purchase")`、CC 代录 `API + "intake"`）；`status`、`intake` 这类通用短名
   在别处带引号出现不算（11-04 误判挡过不相干的合入）。
7. 对照组（11-04 G 块，用户：「我看不懂，我也用不上……一定要达到目的」，所以不做给人看的看板，做成机器检查）：
   同一功能在 ERP / Cowork（以及对话 / 代录、电脑 / 手机）的几行用同一个 `group`（同名页面、同码页头动作、同名 CC 工具与代录钩子自动成组，
   同功能不同名的手写）。规则 5：一组里 ERP / Cowork 缺一边又没写 `na`，或同一端某行的测试比组里最强的兄弟弱 → 失败，
   除非在 `sibling_baseline.txt`（只许减少）。改到组里一行时，影响清单列出同组兄弟入口与各自的测试强弱。
8. CC 覆盖与一致（ADR-027，11-08）：CC = 产品网页能做的事 + 代录。
   - 覆盖：ERP / Cowork 的网页动作行（`page-action`、`nav-page`）写 `cc = ["<CC 工具>"]`，确实不适合对话的写 `cc_na = "<原因>"`；
     两个都没写 → `check-product-map.py` 失败，除非在 `cc_baseline.txt`（存量，只许减少）。新加网页功能没配 CC 工具就拦在这里。
   - 一致：`scripts/check-cc-tools.py`（候选离线车道，要导入两个产品的工具声明）比对两产品同类工具去前缀后的步骤名、译文、参数、必填、
     「允许」卡片与 modes；确属产品差异的登记在 `cc-tools-baseline.txt` 并写原因（只许减少）。比对规则的单测 `tests/test_check_cc_tools.py`。
9. 部署接线（11-04 E 块）：
   - 镜像构建时 `check-product-map.py --export` 生成 `scripts/production/product-map.json`（配置分类、上线必验行与探针、只能真机的行），随部署工具同步到生产机。
   - **部署前租户配置对比**（`scripts/production/check-tenant-config.py`）：`deploy.sh --dry-run` 与正式部署构建前各经一次 SSH 跑一次，
     服务器激活前（`deploy-run.sh` 的 config 步骤）用镜像里那份再跑一次。在各产品 web 容器里读站点配置（不进数据库容器），
     按 `config.toml` 分类：`same` 正式租户与测试租户（test 开头，优先同产品名的 test<产品>）不同、`shape` 不满足 `pattern` → 拦部署，没有绕过开关；
     `presence` 只报告；密钥类在容器里就换成「有」，不比值、不打印。要放行就改租户配置，或在地图里改分类（走评审）。
   - **部署前 LIFF 落地地址**：`deploy.sh` 的配置对比读回站点配置后，在本机对每个配了 LIFF 的站点跑 `check-liff-endpoints.py`（只读 HTTP），不对就拦部署（11-04 事故回放待补项 A）。
   - **部署后逐租户入口检查**（`scripts/production/check-tenant-entries.py`，接在 `deploy-readback.sh` 的 LIFF 检查后面）：
     每个正式租户 × 它那个产品的每个上线必验行跑探针——`liff`（照 LINE 的走法：本站入口转本站 LIFF，再走 LIFF 落地地址接路径、
     带 `liff.state` 两种地址，站内每一跳不许 4xx / 5xx；一个 `pearnly_line_*` 都没有的租户算没开 LINE，跳过并记 NOTE，有频道却没 LIFF ID 才算问题）、`http`、`assistant-gate`（不登录开 `/assistant` 要转到 CC 入口并带 `?site=`）。只读、不登录、不写。
   - **本批真机单**：`deploy.sh` 在回读之后（演练在末尾）按上次放上生产到这次的改动打印命中的上线必验行与只能真机的行（`check-product-map.py --batch`）。
9. 登录后端到端与站外设置（11-05，[方案](../work/2026-11-05-product-map-next.md)）：
   - 回归实验室没有身份服务与 fatcc.com 入口，登录之后的行为（静默登录、跨站切换、退出、在 CC 里点了会不会跳出去）由 **e2e 场景**
     （`tests/e2e/registry.toml`）在部署回读通过后、用专用 e2e 账号对生产上的测试租户跑；正式租户不登录。地图行用 `e2e:<场景 id>[@端]` 引用；
     场景写了 `since`（第一次真实跑通过的日期与提交）才能被引用、才算绿，影响清单与本批清单标「部署后跑」——合入前没有它兜底。
   - 不在 site_config 里的设置（Keycloak realm 与客户端、LINE 频道 / LIFF / 登录频道、fatcc.com 入口登记、DNS、证书）在 `config.toml` 的
     `[ext."<引用>"]` 分类（same / shape / presence，写 check、reads、where）；地图行的 `kc:` / `line:` / `liff:` / `ext:` / `dns:` / `tls:` 依赖
     必须有同名一节（规则 2），部署前对比按它读。
   - **部署前站外设置对比**（`scripts/production/check-external-config.py`，`deploy.sh` 的 `external_gate`，接在 LIFF 落地地址后面）：
     生产机那段 `external-config-collect.py` 与租户配置对比**同一次 SSH**（压缩后经命令行传入、不落文件），用只读客户端 `pearnly-config-reader`
     读两个账号池、在各产品 web 容器里用站点自己的频道凭据读 LINE、在 billing-web 里读 fatcc.com 登记，只交回推导事实（客户端密钥两端一致在生产机上
     用一次性盐比 HMAC，只交回一致与否）；本机再读 Cloudflare、证书、LINE 登录回调。「应有」从 `bootstrap-auth` / `configure-ai-entry` /
     `configure-line-login` / `site-step` 导入，不另写。`same` / `shape` 不对、缺入口登记、客户端密钥不一致、Keycloak 或登记读不到 → 拦部署，没有绕过开关；
     `presence`、LINE 一时连不上、测试租户切在测试机 → 只报告。`[ext]` 里新登记的一节没有对应检查也拦（`test-check-external-config.py` 同时核）。
     LINE 的 redelivery、频道关联、LIFF 尺寸 / 作用域（LINE Login 频道密钥只在控制面）读不到，每次列在「读不到」里，留在开户清单与真机单。
10. 站外表面随部署同步（11-28，[记录](../work/2026-11-26-deploy-line-menu-sync.md)；起因：ris 的 DMS 富菜单 9 月开户后从没随部署更新）：
   - 产品在自己的 `hooks.py` 声明 `pearnly_line_surfaces = [{"product": …, "module": …}]`（ADR-009）；声明的模块给 `SURFACE` / `CONFIG` /
     `ready` / `wanted` / `drift` / `publish` / `restore` / `release` / `remount`，菜单名与 `publish()` 同一算法（发布后再对照必须无漂移由测试守住）。共用跑法 `pearnly_core.line_surfaces`
     （`python -m pearnly_core.line_surfaces check|sync|restore --product <产品>`，在产品网页容器的 sites 目录里逐站跑）。
   - **激活前预览**（`scripts/production/surfaces-plan.sh`，`deploy-run.sh` 的 `plan` 步骤）：用**新镜像**每个产品起一次性容器
     （`--rm`、`--memory 2g`、`--volumes-from` 网页容器只读、同网络），逐站 `check`：`SUMMARY.changes` 逐套写改了哪些文字字段（旧 → 新）、
     图 `same` / `changed`。缓存隔开：容器里的 `common_site_config.json` 换成副本，所有 `redis://` 指向连不上的地址，新代码的 hooks / 译文
     写不进旧版本正在读的线上缓存。只发 LINE GET、不写库；没跑成 → `failed plan`，线上没动。`deploy.sh --dry-run` 经一次 SSH 跑同一份
     （默认生产正在跑的镜像，从生产机读、不查 GitHub 运行记录；`--digest` 指定已放上去的新镜像），按站点打印「无变化 / 将发布 N 套及每套改了什么 / 跳过」。
   - **部署时同步**：`deploy-run.sh` 三个产品激活后、基础层前的 `surfaces` 步骤逐站 `sync`：有漂移才发布，发布前打 `PLAN` 与 `BEFORE` 行
     （`BEFORE` 原样交回 `restore` 可回退，旧菜单从不删）；发布后给每个有效绑定的人当场重挂并回读——发布前挂着个人菜单的人一个不少、
     都挂到这一版（LINE 说 ID 无效的跳过并计数），再 `drift()` 回读；任何一项不对 → `failed surfaces`，日志给出回退命令。
     没有渠道凭据的站点（DMS 另要 LIFF）、从没发布过的站点（第一次发布归开户 `set_line`）跳过并列在 `SUMMARY`。
     `deploy-readback.sh` 再 `check` 一遍，有漂移即 PROBLEM。
   - **登记闸门**（`scripts/check-external-writes.py`，CI 同名步骤）：生产代码里调 LINE / Keycloak / Cloudflare 且带写动词的函数必须在
     `scripts/external-writes.toml` 登记 kind（`deploy-sync` / `drift-check` / `runtime` / `token` / `probe` / `teardown` / `manual`）与 note；
     新增不登记、登记了函数已不在、`deploy-sync` 却没在 hooks 声明、声明的模块缺函数 → 拦。

## CC 覆盖总表

起因：总表数据 `scripts/impact/cc-coverage.toml` 自 11-15 没动，11-19 起接线、页面引导卡、按账本过滤菜单陆续进了 main，表一直停在旧数（用户 11-22 问「为什么总表没即时更新」）。
11-22 起总表跟着证据走，闸门 `python3 scripts/check-cc-coverage.py`（CI「CC coverage table」同名步骤，全闸门里也跑）双向核：

1. **往上拦**：产品在 `pearnly_guides` 声明了一项业务的某个模式、某种账本，总表那一格必须至少 ◐；完整引导（有确定、结果，写账的有复核，
   不是只有开场一句）登记了真页面点卡从题到结果的流程（`[[row.link]].page_flows`），还标 ◐ → 拦，应标 ✅；账本线（`[line]`：MR.ERP 写账开关常量、
   云端 Express 来源）开着、声明面向那种账本，还标「等 MR.ERP / 等云端」→ 拦。
2. **往下拦**：✅ / ◐ 没有声明、✅ 没有页面流程、账本线关着还标 ✅ / ◐ → 拦；✅ / ◐ 每格要有 `[[row.link]]` 写依据（声明、流程、真模型 / 真机记录、提交）。
3. **登记映射**：引导相关的流程（id 或模块带 guide，或覆盖引导文件）、行 id 带 guide 的真机记录、断言引导地图行的验收场景，都要登记到某一格
   （`flows` / `page_flows` / `model` / `device` / `scenarios`），或在 `[unlinked]` 写为什么不对应某一格；新增引导不在总表加行 → 拦。
   依据要对得上：流程在登记表、真机记录是 `docs/work/` 下固定格式且「通过」、文档摘句（`docs/work/<文件>::<原文片段>`）在那个文件里；
   验收证据按 `check-acceptance.py` 的新鲜度，过期的不算档。
4. **同提交**：**动了引导的分支必须同提交改总表**——相对 origin/main 分叉点，引导声明（业务、模式、账本、来源、有没有复核 / 确定 / 结果）或
   引导相关流程的集合变了，`cc-coverage.toml` 却没改 → 拦。改完 `python3 scripts/check-cc-coverage.py --write` 重写总表第 8 节。

报数按四档：真机通过（真机记录，或测试机 / 线上测试租户 / 真手机上跑过、没过期的验收场景）/ 真模型通过 / 只有服务端（含假模型页面流程）/ 没做；
等 MR.ERP、等云端、等公司接入、范围外另列（「等 ERP 直写采购 / 销售引导」`wait:erp_docs` 11-23 随该引导放开删去）。`--counts` 出一行数，总表第 8 节「按格依据」每格一行。

## 四类副作用

1. **离线**：静态检查、假 transport、无网络单测，可在本任务环境直接执行。
2. **本地数据写入**：Site 测试、草稿、队列、fixture，须确认隔离数据与恢复方式；不借测试清空共享数据库。
3. **外部读取**：登录、查主档也可能挤掉共享账号会话或消耗配额。确认任务范围和账号占用，按读请求安排。
4. **外部写入或付费调用**：DMS 建单、推送 LINE、真实 OCR、账号/渠道配置等只在明确授权下执行；记录目标、操作和回读方式。

已发现 `sample-verify-dms-booking-real.sh` 会真实建订车单并挂附件。`*-real*` 通常需要额外核对，但没有 real 后缀也不能判定安全。预览卡、日志或 HTTP 成功不代替外部系统记录。

## 每次怎样留证据

记录：时间、源码 SHA（未提交变更另记差异）、环境/数据归属、命令或操作、预期、实际、退出码及未覆盖项。日志/截图存受控位置并脱敏，索引写工作包。

分别标记实现、本地验证、CI、部署、外部结果、用户验收为“通过 / 失败 / 未执行 / 不适用 / 阻塞”，并给依据。只有用户确认才记录用户验收；一个层级通过不自动推进下一个层级。历史通过保留原日期，不改写成当前版本通过。

## 架构与开户边界

所有代码工作包先运行 `python3 scripts/check-architecture.py`；构建镜像前的静态检查只有一个入口 `bash scripts/release-static-checks.sh`（先 `npm ci --prefix frontend`），Development checks 与 build-production 都调用它，加减检查只改它；DMS 改动运行 `python3 scripts/check-dms-offline.py`（207 条离线业务断言，无网络）。不要批量执行未审过的 sample 脚本。

使用锁定 Frappe 运行环境、候选源码挂载、`--network none` 运行 `tests/test_cloud_onboarding.py` 和 `tests/test_dms_entrypoints.py`。前者以替身身份服务和数据库验证拒绝边界，后者验证真实框架的导入、RPC 白名单和旧队列路径解析；两者都不证明真实开户、收款或 DMS 写单已经验收。

本次模块搬移另用 `python3 scripts/verify-dms-reorganization.py` 对照固定基线验证 AST 等价。它是搬移验收工具，未来业务有意改变后不应继续作为常规零差异检查。
