# 「实操」统一改名「代录」（2026-11-30）

分支 `pearnly/rename-handson-to-dailu-dc4dda`，基线 main = origin/main = 9c431d0cb。

## 依据

- 用户 2026-11-30 在云端 Express 连接弹窗看到「实操登录」后定：「要统一改成代录，实操不要再出现」。
- 主会话 2026-11-30 审定清单（`~/pearnly-devtools/handoff-1130/实操改名代录.md`）后定四语叫法：中文「代录」；泰文「บันทึกแทน」（任务 งานบันทึกแทน，单独一个提交，用户若改口再换）；英文「Proxy entry」（任务 proxy entry task，标签 Proxy Entry Task / Proxy Entry Ledgers，msgid 与代码引用一起改、翻译包旧行删掉）；日文保持「代行入力」。
- 不归本任务：云端 Express 连接弹窗「实操登录」→「Express 登录」（cloud-stage2-2 窗口，分支 `pearnly/express-cloud-stage2-build`）。

## 范围

- a 类（用户可见文案）：CC 网页模式切换 `OPERATOR.handsOn`；共用层术语表的 4 条代录工具步骤、`Operator Task` / `Operator Ledgers` 字段标签（core、cowork 两份）、`guide.reason.operator_mrerp`、代录任务失效提示；Cowork / ERP 三条已叫「代录」的英文译文（operator entry → proxy entry）。DocType 字段标签随 msgid 改（四个 DocType JSON，modified 同步）。
- b 类（给模型看的）：只改 `pearnly_precheck` 说明里的「hands-on entry」→「proxy entry」。其余工具说明与提示词里的 operator task / operator entry / operator mode 是给模型的内部叫法（`express_operator.tasks.thread_note` 已明说不许对用户这样叫），本次不动，不新增「CC 自称代录」的指令。
- c 类：登记 / 清单类（copy-exempt 原因列、`scripts/impact/*.toml`）与 docs/development、ADR 跟着改；代码注释本次不改（多个分支在动同一批文件）；docs/work 历史记录不动。
- d 类内部标识不改：`op.handsOn`、`express_operator`、`Pearnly Express Operator Task` 等 DocType 名、字段名、mode 值 `operator`、键名。

## 文案清单（`python3 scripts/check-copy.py --report` 第 1 节）

### 1 改动已有文案（需用户先看）

| 来源·键 | 角色 | 中文 旧 → 新 | English | ไทย | 日本語 | 标记 | 登记 |
|---|---|---|---|---|---|---|---|
| assistant·OPERATOR.handsOn | 未知 | 实操 → 代录 | Hands-on → Proxy entry | ทำใน Express | 代行入力 | R-ALIGN | 未登记 |
| pearnly_core·guide.reason.operator_mrerp | 未知 | MR.ERP 账套暂不支持实操 → MR.ERP 账套暂不支持代录 | Hands-on entry is not yet ava… → Proxy entry is not yet available for MR.ERP account sets | ชุดบัญชี MR.ERP ยังไม่รองรับการบันทึกแทน | MR.ERP の帳簿は代行入力に未対応 | R-ALIGN | 未登记 |
| pearnly_core·Checked the proxy entry task | 未知 | 查看了实操任务 → 查看了代录任务 | Checked the hands-on task → Checked the proxy entry task | ตรวจสอบงานทำใน Express แล้ว | 代行入力タスクを確認しました | R-ALIGN | 未登记 |
| pearnly_core·Updated the proxy entry task | 未知 | 更新了实操任务 → 更新了代录任务 | Updated the hands-on task → Updated the proxy entry task | อัปเดตงานทำใน Express แล้ว | 代行入力タスクを更新しました | R-ALIGN | 未登记 |
| pearnly_core·Checking the proxy entry task | 未知 | 正在查看实操任务 → 正在查看代录任务 | Checking the hands-on task → Checking the proxy entry task | กำลังตรวจสอบงานทำใน Express | 代行入力タスクを確認しています | R-ALIGN | 未登记 |
| pearnly_core·Updating the proxy entry task | 未知 | 正在更新实操任务 → 正在更新代录任务 | Updating the hands-on task → Updating the proxy entry task | กำลังอัปเดตงานทำใน Express | 代行入力タスクを更新しています | R-ALIGN | 未登记 |
| pearnly_core·Proxy Entry Task | 标签 | 实操任务 → 代录任务 | Operator Task → Proxy Entry Task | งานทำใน Express | 代行入力タスク | R-ALIGN | 未登记 |
| pearnly_core·Proxy Entry Ledgers | 标签 | 实操账本 → 代录账本 | Operator Ledgers → Proxy Entry Ledgers | ระบบบัญชีที่บันทึกแทนได้ | 代行入力先の帳簿 | R-ALIGN | 未登记 |
| pearnly_core·This proxy entry task has expired. Start a new one. | 未知 | 此实操任务已失效，请新建一个。 → 此代录任务已失效，请新建一个。 | This operator task has expire… → This proxy entry task has expired. Start a new one. | งานทำใน Express นี้หมดอายุแล้ว กรุณาสร้างใหม่ | この代行入力タスクは期限切れです。新しく作成してください。 | R-SENT R-ALIGN | 未登记 |
| pearnly_cowork·Proxy Entry Ledgers | 标签 | 实操账本 → 代录账本 | Operator Ledgers → Proxy Entry Ledgers | ระบบบัญชีที่บันทึกแทนได้ | 代行入力先の帳簿 | R-ALIGN | 未登记 |

译文改动（中文未变）：`push.operator_owned`（Cowork）/ `express.reason.operatorOwned`（ERP）英文 This document is in an Express operator entry → This document is in an Express proxy entry；`mrerp.reason.accountBusy` 英文 This MR.ERP account is in an operator entry → This MR.ERP account is in a proxy entry。

泰文（单独提交，中文不变，属译文改动）：

| 键 | 旧 → 新 |
| --- | --- |
| assistant·OPERATOR.handsOn | ทำใน Express → บันทึกแทน |
| Checked the proxy entry task | ตรวจสอบงานทำใน Express แล้ว → ตรวจสอบงานบันทึกแทนแล้ว |
| Updated the proxy entry task | อัปเดตงานทำใน Express แล้ว → อัปเดตงานบันทึกแทนแล้ว |
| Checking the proxy entry task | กำลังตรวจสอบงานทำใน Express → กำลังตรวจสอบงานบันทึกแทน |
| Updating the proxy entry task | กำลังอัปเดตงานทำใน Express → กำลังอัปเดตงานบันทึกแทน |
| Proxy Entry Task | งานทำใน Express → งานบันทึกแทน |
| This proxy entry task has expired. Start a new one. | งานทำใน Express นี้หมดอายุแล้ว กรุณาสร้างใหม่ → งานบันทึกแทนนี้หมดอายุแล้ว กรุณาสร้างใหม่ |

## 核过、不改的两处（code-review medium，主会话 11-30 定）

- CC 桌面版 `companion/src/companion/worker.py` 代录兜底的 `ack_failure("guided entry keys are not supported for operator entry", error_code="PAYLOAD_INVALID")`：
  界面按错误码显示术语表的四语文案（`intake.error.PAYLOAD_INVALID` / `express.code.PAYLOAD_INVALID`「CC 桌面版无法读取此发票，请核对字段后重新提交」），
  英文原文只是内部记录，不是用户可见文案，不改（改它还要发 CC 桌面版）。
- 给模型看的工具说明里的 operator task / operator entry / operator mode（`assistant/tools.py`、`assistant/write_plan.py`、ERP `express/cc_tools.py`）：
  是给模型的内部叫法，`express_operator.tasks.thread_note` 已写明不许这样对用户说；不在用户可见处，本次不改，也不进旧称检查（`tests/test_proxy_entry_name.py` 的 PROMPT 只拦实操 / hands-on / ทำใน Express）。

## 验证（2026-11-30，头 c13ff0f1b 之前的 573758393，同一份产品代码）

- `python3 scripts/check-copy.py`：拦截 0；`python3 scripts/i18n-build.py --check` PASS；`tests/test_proxy_entry_name.py`（全量基线 0）、`tests/test_check_copy.py`（含 R-OPNAME）、`tests/test_cc_desktop_name.py`、`tests/test_cc_operator.py`、`tests/test_express_operator_tasks.py` 通过。
  另核：临时加一条带「实操 / hands-on / ทำใน Express」的新词条，R-OPNAME 三种语言都拦、全量守卫也红。
- 本地全闸门 exit=0；候选离线（线上镜像 4b5dec8b）LANE EXIT 0，118 组。
- 本机实验栈 pearnly-dailu-lab：模式切换 / 代录开始卡 / 侧栏 / 代录采购 6 条流程 13/13（新旧数据、电脑 + 手机）；`--changed --base origin/main` 9 条 19/19。
- 真引擎（实验栈改接真接口，用实验室自己的 dev 智能体，6QAA 密钥，不碰生产智能体）：erp-new 的 CO-00001、当月，直写、代录各一段，每段中、英各问一句「还要定什么、现在是哪种录入方式」。
  回复里没有「实操 / hands-on / operator task / entry / mode / ทำใน Express」；直写说「直接写入 / direct write」，代录说「这个对话用的是代录方式 / CC Desktop enters the documents into Express for you」；
  工具调用照常（直写 erp_list_documents；代录 operator_sources、operator_start、express_operator_status、erp_list_documents）。
  限制：这家当月没有单据，CC 没有调到 pearnly_precheck（改了说明的那个工具），说明这一词的改动只是随工具声明交给了模型、没有单独被触发。
