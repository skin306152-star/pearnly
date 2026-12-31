# 剩下的那本账套被直接选上（12-31，D-222 漏网）

**现象**（真机）：一家公司连着两本同名账套，用的是服务器那本；那本不见了。LINE「采购销售录入 → 本地 Express」打税号，只对上本机那本就直接选上，卡片上也看不出换了，单写进了本机那本。

**原因**：12-29 只在「整条连接只剩一本」那条路核了「选过的那本不见了」，「打字只对上一本」没核。另外 LINE 里点选的账套不记成「公司选过」，只看选过认不出来。

**改法**
- 判断放一处（`companies/left_over.py`）：公司用的那本此刻用不了（不在目录里、写不进），目录里还能选的就是「剩下的那本」。用的是哪本：公司选过的；没选过的，看这家这一期最近一次写成的是哪本（账套登记上原有的 `last_written_at`，账套从目录消失后登记还在）。写过剩下的这本、或在待处理、对话、任务表单里选了它以后不再问。
- 账套目录（`connections.service.targets`）给剩下的那本带标记。LINE、网页、任务表单读同一个标记：不自动选、不预选，名字后面带位置（同名账套原有的写法）。人点了照用。
- 判断出错时全部按「要人选」处理。
- 没有新文案。不加表、不加列。

| 入口 | 结论 |
| --- | --- |
| Cowork LINE 打字查找只对上一本 | 本次修 |
| Cowork LINE 连接上只剩一本 | 12-29 修过，换成同一个判断，另认「一直写的那本」 |
| Cowork LINE 识别卡片的账套名 | 本次修：同名的、剩下的那本带位置 |
| 网页「新建录入」弹窗（含票上补选账套） | 本次修：文件夹里只剩一本时自动选上；上次选的那本没了改预选默认的 |
| 网页录入规则（文件夹任务）表单 | 本次修：同上；打开原有任务，它的账套没了会预选成别的，顺手保存就换了 |
| CC 网页的定时任务表单 | 本次修：打开以前按固定账套建的任务，同上；按公司新建的原来直接用剩下那本（真机发现），改成不预填、带位置请人选（真机与实验栈流程过） |
| 资料区 / 引导卡上传，不在对话里 | 本次修：票上去向仍记这家用的那本，不改记剩下的 |
| Cowork 新对话的默认账套（直写、代录） | 12-29 修过，本次另认「一直写的那本」 |
| Cowork 定时任务到点、自动推 | 公司选过账套的：12-29 起停下进待处理。没记过选择的：原来不停、会写进剩下那本，本次改成也看「一直写的那本」，停下进待处理；人选一次就记成这一年的选择，同组的接着推（离线用例、实验栈真库；真机只到判定函数） |
| Cowork 对话、代录写账 | 没逐格跑；读码看只写对话选中的那本 |
| 推送时没带账套 | 没逐格跑；读码看服务端一律拒绝 |
| ERP 单据、收款、MR.ERP、主档同步、新对话 | 单据：真机 12-31 下午跑过，选过的那本不见时停住、回来接着写。收款、MR.ERP、主档同步、新对话：没跑，读码看同期几本必须选一次、选过的不在就停 |
| ERP 收银跨年退货找原单账套 | 没跑；读码看是有意不同：原账套换了编号时用同一年唯一的那本，只取原单资料，退货写哪本另按账套规则定 |
| MR.ERP 账套（Cowork） | 只按「公司选过」认；MR.ERP 没有写入登记 |
| DMS | 不写账套，不涉及 |

**照实说**：从没选过、也没写过的公司，说不出用的是哪本，只剩一本时照旧直接选上（用户 12-22 定）。账套换了位置、但文件号还是同一本的，不算不见；旧版 CC 登记的没有文件号，分不出是同一本还是副本，按不见了请人点，写过一张就不再问。

## 真机记录（12-31，测试机 1 + 三星）

- 真机记录 | cowork.line.message.text | 2026-12-31 | ab0c1d98a | 测试机 1 + 三星 · CC 1.12.81 | 通过 | 用的那本不见了，打税号列出剩下那本、带位置，点了才选；打公司名也不直接选；加回后同名两本都带位置 |
- 真机记录 | cowork.line.postback.cowork_save | 2026-12-31 | ab0c1d98a | 测试机 1 + 三星 · CC 1.12.81 | 通过 | 识别卡片账套行带位置；加回后选原来那本，单写进那本，同名的另一本零变化 |
- 真机记录 | cowork.desk.pearnly-intake.action.intake.action.new | 2026-12-31 | ab0c1d98a | 测试机 1 + 三星 · CC 1.12.81 | 通过 | 只剩一本不自动填，下拉带位置 |

- 真机记录 | cowork.desk.pearnly-intake.action.cowork.folder.new | 2026-12-31 | da0591fd5 | 测试机 1 · CC 1.12.81 | 通过 | 文件夹任务弹窗：剩下那本不自动填，选项带位置 |

第一轮真机不通过、第二轮（da0591fd5）通过：CC 定时任务按公司新建，账套栏空着请人选、选项带位置。第二轮另核：没选过记录、一直写的那本不见了，任务到点与自动推的判定函数都停下（上一轮的头会回剩下那本）；LINE 打税号、网页新对话不替人选。
没测到：资料区上传（只有单测）；真跑一次定时任务（实验栈真库补了推送那一步：停进待处理、推送记录 0 条；到点触发、读文件夹没跑）；打开旧任务只在实验栈流程里跑过。
提交号是变基后的；真机跑的是变基前内容相同的提交。

## 共用件连带回归（`scripts/check-impact.py`，D-222 与 D-287 一起）

| 入口 | 结果 |
| --- | --- |
| cowork.page.intake、cowork.connections、shared.navigation、cowork.assistant、cc.assistant、cowork.companies | 通过（只指流程走到的部分）：实验栈受影响流程 43 条 89 格（头 14bf89b90，过 86；其余 3 格当时全闸门同时在跑，逐格单跑都过） |
| cowork.line.chat、cowork.line.card-result | 通过：只测了选账套、出卡、保存写账这一段，见真机记录 |
| cowork.line.webhook-sim | 没测到：没跑冒烟脚本；LINE 流程 `cowork.line.lane`、`cowork.book-left-over` 过 |
| cc.operator.page、cc.operator.start-card、erp.cc.write | 通过：D-287 真机代录提交，见另一份记录；离线用例过 |
| erp.cc.masters、cowork.cc.channel | 没测到：没有逐项点；真库并发与离线用例过 |
| erp.cc.chat-push、erp.mrerp.direct、erp.collection.server、erp.line.collection、erp.cc.stocktake、erp.cc.collection、erp.search.documents、shared.typed-search | 通过：离线用例（全闸门、候选离线） |
| cc.settings.connection、cowork.cc.mrerp-setup、cowork.mrerp.catalog、cc.mrerp-login | 没测到：没有连 MR.ERP、没点设置页；流程 `cowork.mrerp-login` 过 |
| erp.cc.connect、erp.cc.stock-void、erp.cc.companies、erp.page.collections、cc.desktop.bridge、cc.desktop.cloud-express、cc.remote、control.assistant、shared.assistant、cc.operator.thread、cowork.cc.troubleshooting、cowork.cc-chat.push、cowork.express.push、shared.shell-gate、cowork.ocr、cowork.execution、cowork.tax-documents | 没测到：没有单独点；只经过改动的共用文件，离线用例过 |
