# Cowork LINE 卡片：保存被拒后点「取消」回了「已保存」（窗口 11，12-03 夜）

- 来源：窗口 5 接手 12-03 Cowork 车（6b4bbf893）真机：复核卡行金额 231 与小计 230 对不上，点「保存」回「明细合计与票面金额不一致」，
  服务端已有推送记录（manual / items_mismatch，没写 Express）；接着点同一张卡「取消」回「已保存」、记录也没删。截图
  `~/pearnly-devtools/train-1203/cowork3/41、44`。主会话 12-03 定：单开本分支、进本批。基线 origin/main da7dd74d7。
- 不是取号等锁（series-lock）引入的：11-19 卡片取消（1aaf854f7）起就这样。

## 原因

1. `push/application/card_save.cancel`：票上有任何推送状态（`last_push_status`）就当「已推出去」不动（``kept``）。保存被拒也在票上留了状态。
2. `line/save._save`：``kept`` 一律回「已保存」。

## 改

- `card_save.cancel`：只有推出去了（录入中 / 成功）、结果不明（账本里可能已有）或已完成（仅识别）的不动；被拒、失败这类从没写进 Express 的
  照常删（同列表删除 `history.removal.delete`），回「已取消」。删的那一刻正好在推送（列表删除跳过推送中的）也不动。
- `line/save._save`：取消时不动的那种回这张此刻的结果（成功 · 单号 / 结果不明），不说「已保存」；还在录入的同「保存」等回执（先三个点，回执到了回结果，
  等不到才回「录入中」+【查看结果】——过程词不当场回，`tests/test_line_receipt.py` 守门）；仅识别已完成的照旧「已保存」。
- 文案：全是现成词条（Cancelled、Succeeded、Entering、Result unknown、Saved），不新增。

## ERP 同类（核过，不改）

- ERP 卡片「保存」被拒（`integrations.intake.save_card` 里 `frappe.throw`，入口整笔回滚）不留任何状态，记录仍是待处理；
  `cancel_card` 照常落成已取消。已入账的回原单号（不说已保存）。没有这个问题。

## 验证

- `tests/test_cowork_line_intake.py`（镜像内）：被拒后取消 → 删、回已取消；结果不明 → 不动；删时正好在推 → 不动；
  录入中 / 成功 → 不动，回此刻结果；仅识别已完成 → 已保存。
- 真机交窗口 5 接手（三星 + Cowork-test）：造一张明细对不上的票 → 保存（回不一致）→ 同一张卡点取消 → 回「已取消」，录入列表这张没了。
  产品地图要的记录（`cowork.line.postback.cowork_cancel` 等，以检查提示为准）测后补进本文件。

## 真机（窗口 5 接手，Cowork 车 703e01d32，12-04）

真机记录 | cowork.line.postback.cowork_cancel | 2026-12-04 | 703e01d32 | 三星 R92W60HEQPF + Cowork-test | 通过 | 被测头含 f2b84fcfd。保存被拒后取消回已取消、记录与推送记录删除；保存成功后取消回成功·单号（HP691203-005）、记录保留

- 没测到：推送还在录入中时点取消（时机难造；由 `tests/test_cowork_line_intake.py` 与 `tests/test_line_receipt.py` 守住）。
