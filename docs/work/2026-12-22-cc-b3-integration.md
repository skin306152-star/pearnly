# 第三批集成：CC 桌面版 1.12.51（2026-12-22）

集成分支 `pearnly/cc-b3-integration`，基线 main 008ea28bd。不直接进 main，由主会话排。版本号跳过 1.12.50（云端测试包用了）。

## 收了什么

| 来源 | 头 | 记录 |
|---|---|---|
| cc-desktop-misc | 5bd6cf362 | [小项](2026-12-22-cc-b3-misc.md) |
| cc-limits-companion | `pearnly/nice-murdock-45d325` 的头 | [限制整改四条](2026-12-22-cc-limits-companion.md) |
| cc-operator-void，17:30 起 cc-operator-2 | ef0831b51 | 代录录单错位、半张单、原因句、一次出题；等电脑时停止（同一改动第一批另有一份，变基时消掉） |

## 集成分支含哪些提交、对应哪个测试包

测试包都是 1.12.51，靠提交号与 sha256 区分。本机存放：`~/pearnly-devtools/1222/ccb3-packages/<提交短号>/CC-Setup.exe`（GitHub 上只留 1 天）。

| 包 | 集成分支提交 | 含 | GitHub 运行 | sha256 |
|---|---|---|---|---|
| 1 | f4f3d8e61 | misc 5bd6cf362、限制整改四条与地址说明、代录到 e2a2fa8e9 | 51007931238 | 17a5df86da83178a0d688ce6490c2e02c28d7fd66a156f9423f27b464b0e13bc（没交付） |
| 2 | cce19e7d4 | 包 1 加代录到 56ad9928c（等电脑时停止的两处补丁、单位与税码预检、叠框、逐步留证默认关） | 51012368839 | ee5741db0e0e31309aafba4c9c051c205dd442303ac58084f234239ee7ec7a80 |
| 3 | 6af9f92c2 | 包 2 加代录到 00dbb8771（单价按账套小数位、折扣格只放凑整的几分、数量位数开工前停、停止时重做作罢、代录收到期日 = 载荷 27） | 51015164817 | cbaff1bccf710e8f5eed3035406f59707beab67addc10c0f79529f7d40b7a546 |
| 4 | b7212023d | **真机不过，不要用**（每张单停在第 1 行单位框：填完单位没按「确定」，作废占号）。包 3 加代录到 6287da3b6：作废没成功如实报、合计只有「-」不停整批；7 行以上明细录得全、读回比对数量；按直写的单位与倍数录；税口径、关账期间、票号超长、主仓开工前按直写判；品名为空的物料不错位；新库存品没有可用单位就等人选（去留 23:00 定，退回补丁 `退回-单位让人选一次.patch`） | 51022907414 | b859c2821b492477a4a715089f7409ba40bf8be01ecca0068b84e44ce4eaaa3f |
| 5 | 846faea7f | 包 4 加代录到 0c6e26548：单位框按「ตกลง」关（D-14）、每行折扣格写成应有的值（D-12）、供应商档税率 0 而票面有税的开工前停（D-13）、代码审查 6 处 | 51028721884 | 7d8d259c5cec53613fcb412b8b58e47f9ef6f5e6e05278960aeec8392da6401d |
| 6 | 305d94c95 | 包 5 加代录到 ab65450fd：凑整改填单头折扣、供应商税率 0 按票面税率录、低于成本照存、清掉对方档带进单头的默认折扣、找不到要填的格就停、换单位的行开工前停（D-11 止血）、同名免税与应税新物料各问单位、排在后面的单写明在等哪张（D-16，**服务端与 CC 前端也改了，测试栈要一起更新**） | 51041775479 | c62f528e6944fcc60a0d2c3cddf4d8c99b021de58bf72e6db5c3af5c31a7d9bf |
| 7 | 0a9b9d7a9 | 包 6 加代录到 ef0831b51：换单位的行能录（D-11，真机不过就只 `git revert 82ba657b5`，退回开工前停）；服务端：任务还在录时点停止，停止指令交到电脑（a8c0c8cdc） | 51052013334 | 451a89f047dfa6fddd22d71a793c7d113e68dd17c5ddbfacf8014e75d2fc4fde |

## 发版顺序

1. 第一批（cc-chat-models 的价目）先进 main，本分支再变基；在那之前闸门的 `tests/test_ai_usage.py` 价格比对会红一条。
2. 服务端先部署，再发 CC。两个电脑 DocType（`Pearnly CC Device`、`Cowork CC Desktop Device`）各加一栏 `update_hold`，要迁移。
3. 没更新的 CC（1.12.49、1.12.27）配新服务端照常：约定由 `tests/test_companion_contract.py`、`scripts/check-cc-version-skew.py` 守。
4. **载荷 27（代录单带到期日）**，主会话 12-22 定：带到期日的代录单一律带键、盖 27，不按电脑版本降级；不带到期日的不盖 27，旧电脑照常领。
   影响面只有「带票面到期日的代录单 × 还没更新的电脑」：转人工「CC 桌面版版本过旧」，更新后用原按钮再交；直写不受影响。
   人在复核里确认过的到期日，不悄悄录成另一个。部署顺序：服务端 → 识别 → **马上发 CC**。处置已登记在 `scripts/release-live-cc.json`，
   CC 正式版发出后删掉这一条。
5. **正式版版本号**：1.12.50–1.12.53 都被测试包用过，冻结时改成没用过的号（1.12.54 或更高），`version.py`、README 与本文一起改。
6. **「新物料没单位」**：让人选的那一版 23:00 定赶不赶得上。赶不上就只摘代录 1ddc0bf09（本分支 433b367a3）里默认单位那两个文件的改动
   （`stock_defaults.py` 与它的测试），回到与线上一致，同一提交里的税码、叠框、无单位预检留着。
   叠到包 6 之后改成两步：先 `git revert 85ea891e6`（同名免税 / 应税各问单位），再 `git apply ~/pearnly-devtools/1222/退回-单位让人选一次.patch`（已试过）。

## 已知的红（逐条写解除条件，别的红都要查）

| 检查 | 原因 | 解除条件 |
|---|---|---|
| Development checks「Verify every Anthropic call … with its cost」（`tests/test_ai_usage.py`，`KeyError: 'claude-opus-5-6'`） | cc-desktop-misc 在 `express_operator/ai.py` 加了 5.6 的价，`ai_usage/prices.py` 还没有 | cc-chat-models 进 main 后变基。只是价目比对，不影响桌面测试包 |
| `check-product-map.py` 两行缺真机记录 | ERP LINE「保存」「取消」的结果文字改了 | LINE 真机各一张通过并补记录 |

GitHub 上的 Development checks 停在第一条，后面的步骤跑不到，所以每次叠完以本机全闸门为准。

## 发版矩阵（这一版起，主会话 12-22 定）

代录修复还在叠，等 `companion/src` 冻结、最终头推上远端后才跑；冻结后再改 `companion/src` 就要重跑。

1. 回归 65 格在 GitHub 上跑：`gh workflow run cc-matrix.yml --ref pearnly/cc-b3-integration`（12 台机器，12-22 实测 32 分钟）。工作流成功只说明结果收齐，
   不等于格子通过。产物只留 1 天，当天下载，在本机合并、登记，命令见 [矩阵上 GitHub](2026-12-22-cc-matrix-on-github.md)。
2. 其余 62 格与退回演练同时在两台测试机上跑，时段由主会话排。
3. 两边合起来 `express-matrix.py check` 要 127/127。GitHub 跑不成就整套退回测试机，不少跑。
4. 第一次正式用，记下整套实际耗时，替掉「62 格约 2 小时」的估算：开始 ____，GitHub 收齐 ____，测试机跑完 ____，登记通过 ____。

## 真机

清单见 [发版检查](2026-12-22-cc-next-release-checks.md) 的 A–F 与 G（代录）。

真机记录 | erp.line.postback.erp_save | 2026-12-22 | 7fbffc814 | 无 | 没测到：集成阶段，等排真机时段 | 新建供应商、地址放不下时结果多一行
真机记录 | erp.line.postback.erp_cancel | 2026-12-22 | 7fbffc814 | 无 | 没测到：集成阶段，等排真机时段 | 取消已写成的单时回同一句结果
