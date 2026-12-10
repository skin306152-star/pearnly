# DMS LINE 订车：车型主档没有生产年份时问一次

- 分支 `pearnly/dms-ask-manuyear`，工作树 `/Users/skin/pearnly/.claude/worktrees/dms-ask-manuyear`，基线 `b9f2ee10b`（origin/main）。
- 依据：用户 12-10「改成问一次」；口径与数据见 [全量同步任务记录](2026-12-10-dms-full-sync.md) 2.2 / 2.4 节、[评估](2026-12-10-dms-full-sync-评估.md) H 节。

## 背景

- DMS 订车单的 ปีที่ผลิต（生产年份）必填：原生表单为空就拦、必须 4 位数字；选车型时原生脚本从车型主档带年份，员工可改 / 补。
- 我们原来直接取车型主档年份，员工在 LINE 没地方填：ris 550 个车型 85 个没年份；近 30 天 RNE10 推送 3 次全被 DMS 拒。

## 改动

| 位置 | 改动 |
| --- | --- |
| `masters/master_rows.py` | `car_manuyear(row)`（车型下拉行第 13 列）、`valid_manuyear(text)`（不能空、4 位数字同原生；佛历换公历、超出范围不收） |
| `booking/conversation/booking_qa.py` | 选车型后主档没有年份 → 进 `manuyear` 步问一次；输入不合格原步重问；合格存 `answers.manuyear` 再接原来的下一步（含修复流程）；换车型清掉 |
| `booking/conversation/qa_cards.py`、`booking_qa_pages.py` | 新问句 `TXT_ASK_MANUYEAR` |
| `booking/booking_car_details.py` | 确认卡规格行：主档没有年份时显示员工填的（主档有就用主档的） |
| `contracts/models.py`、`booking/service.py` | 订车载荷加 `manuyear`（员工填的），从逐问答案带入 |
| `client/client_ops.py` | `txtmanuyear` = 车型主档年份，否则员工填的；两者都没有不发给 DMS（`ERR_DMS_MASTER_UNMATCHED`） |
| `masters/master_contract.py` | 确认时主档复核：车型没年份且员工没填 → 按「主档对不上」退回重选车型（选车后会再问） |

车型主档有年份的车：行为不变，不问。白天其它路径不变。

## 新增文案（`check-copy.py --report`）

| 键 | 中文 | English | ไทย | 日本語 |
| --- | --- | --- | --- | --- |
| `dms.card.qa.TXT_ASK_MANUYEAR` | 生产年份 — 请输入 4 位数字 | Model year — type 4 digits | ปีที่ผลิต — กรุณาพิมพ์ตัวเลข 4 หลัก | 年式 — 4 桁の数字を入力してください |

确认卡上的规格标签沿用已有的 `dms.card.car.year`（ปีผลิต），没改已有文案。

## 代码审查（code-review medium，12-10）

- 改 1 条：停在问年份那一步时，车型按钮照样认，选错车可以直接改选（不必先填年份）。
- 佛历：主会话 12-10 定（通用常识）——车型主档都是公历，员工填的落在佛历区间（≥ 2400 且 ≤ 当年佛历 + 1）自动减 543
  换成公历（2568 → 2025、2569 → 2026）；大于当年公历 + 1 又不在佛历区间的原步重问（如 3000）；其余 4 位照原生收。
  确认卡规格行显示换算后的公历年份；问句不加说明。

## 检查

- `check-architecture.py` PASS；`check-dms-offline.py` 全部 PASS；`check-copy.py` 新增 1、拦截 0；`check-product-map.py` 没有改到地图入口。
- 新增单测：`tests/test_dms_recording_fixes.py::ManufactureYearTests`（有年份直接进颜色、没年份问一次且校验同原生、修复流程、主档复核、确认卡显示）；
  `scripts/sample-verify-dms-client.py`（推送取主档 / 取员工填的 / 两者都没有不推）。
- `check-impact.py`：`dms.line.chat`（订车逐问）要实测。

## 测试环境实测（12-10 16:23，测试机1，testdms，与同步修复合并实测）

验收场景 `acc.dms.line.booking`（LINE「确认建单」同一入口，真写 DMS-TEST，建完原生作废；用户 11-23 授权）：

| 车型 | 员工年份 | 结果 |
| --- | --- | --- |
| DM-2D19（主档没年份） | 2025 | 建单 BK000002612000002 成功，读回 `txtmanuyear` = 2025，原生作废已确认；全部检查项通过 |
| Test（主档有年份） | 不填 | 建单 BK000002612000003 成功，已作废；全部检查项通过 |

证据：`~/pearnly-devtools/acceptance-runs/20261210-162314-23849c5cb`、`20261210-162334-23849c5cb`。
没测到：LINE 真机对话里的问句与 2568→2025 换算（单测覆盖；真机走完整订车要拍身份证、付费识别，没做）。
