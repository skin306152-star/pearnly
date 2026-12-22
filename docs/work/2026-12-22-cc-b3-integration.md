# 第三批集成：CC 桌面版 1.12.51（2026-12-22）

集成分支 `pearnly/cc-b3-integration`，基线 main 008ea28bd。不直接进 main，由主会话排。版本号跳过 1.12.50（云端测试包用了）。

## 收了什么

| 来源 | 头 | 记录 |
|---|---|---|
| cc-desktop-misc | 5bd6cf362 | [小项](2026-12-22-cc-b3-misc.md) |
| cc-limits-companion | `pearnly/nice-murdock-45d325` 的头 | [限制整改四条](2026-12-22-cc-limits-companion.md) |
| cc-operator-void | 56ad9928c | 代录录单错位、半张单、原因句、一次出题；等电脑时停止（同一改动第一批另有一份，变基时消掉） |

## 集成分支含哪些提交、对应哪个测试包

测试包都是 1.12.51，靠提交号与 sha256 区分。本机存放：`~/pearnly-devtools/1222/ccb3-packages/<提交短号>/CC-Setup.exe`（GitHub 上只留 1 天）。

| 包 | 集成分支提交 | 含 | GitHub 运行 | sha256 |
|---|---|---|---|---|
| 1 | f4f3d8e61 | misc 5bd6cf362、限制整改四条与地址说明、代录到 e2a2fa8e9 | 51007931238 | 不交付验收，被包 2 取代 |
| 2 | 本文件所在提交 | 包 1 加代录到 56ad9928c（等电脑时停止的两处补丁、单位与税码预检、叠框、逐步留证默认关） | 待填 | 待填 |

## 发版顺序

1. 第一批（cc-chat-models 的价目）先进 main，本分支再变基；在那之前闸门的 `tests/test_ai_usage.py` 价格比对会红一条。
2. 服务端先部署，再发 CC。两个电脑 DocType（`Pearnly CC Device`、`Cowork CC Desktop Device`）各加一栏 `update_hold`，要迁移。
3. 没更新的 CC（1.12.49、1.12.27）配新服务端照常：约定由 `tests/test_companion_contract.py`、`scripts/check-cc-version-skew.py` 守。

## 真机

清单见 [发版检查](2026-12-22-cc-next-release-checks.md) 的 A–F 与 G（代录）。

真机记录 | erp.line.postback.erp_save | 2026-12-22 | 7fbffc814 | 无 | 没测到：集成阶段，等排真机时段 | 新建供应商、地址放不下时结果多一行
真机记录 | erp.line.postback.erp_cancel | 2026-12-22 | 7fbffc814 | 无 | 没测到：集成阶段，等排真机时段 | 取消已写成的单时回同一句结果
