# 数据保留（2026-12-26）

用户 12-26 定：没生成票的原图留 180 天后删；删对话时 CC 的操作记录一起删；LINE 没取走的消息留 90 天后删；DMS 扫描页的身份证照片照原来的 7 天真的删掉。三产品按类做，不加开关、不加提示。

## 规则写在哪

| 件 | 判据与做法 | 真站点用例 |
| --- | --- | --- |
| 没生成票的原图 | `pearnly_core/originals/retention.py`（一轮怎么跑）、`pearnly_cowork/files/retention.py`、`pearnly_erp_portal/integrations/retention.py`，挂各自的 daily | `scripts/test-cowork-retention-native.py`、`scripts/test-erp-retention-native.py` |
| CC 操作记录 | `assistant/toolrun.py` 的 `forget`（删对话的同一笔事务）、`prune`（daily，补收对话早已删掉的） | `scripts/test-assistant-runs-native.py` |
| LINE 没取走的消息 | `line_ui/outbox.py` 文件头；每条带期限，Redis 到期自己清，没有定时任务 | `scripts/test-line-outbox-native.py` |
| DMS 身份证扫描照片 | `intake/scan.py` 的 `purge_expired`，并在已有的每 5 分钟清理上，一轮最多 200 张 | `tests/test_dms_scan_retention.py`（真目录真文件） |

## 不删的（容易误删）

- Cowork：有 50 ทวิ 参考记录的（没成票，但报税草稿在读）、识别还没落定的、扣费没结清的、文件夹任务没做完的。
- Cowork 识别失败的批次不会变成「失败」，停在 `admitted` / `recognizing`，要看任务单；用户删票走的 `files.service.purge` 仍把它们当识别中。
- ERP 收单识别成了没提交（`ready`）、拒绝了没撤回（`rejected`）：从最后一次动静起满 180 天只删原图，记录留着。同一份附件再交靠记录认出已识别过，删了会再扣一次费。原图没了仍按 `file_hash` 当识别来的票，写账前照样核票面合计。
- ERP 10-18 以前存在本机、没挂单的文件：分不清是不是票。
- LINE 待出卡名单（`line_ui/waiting.py`）：已扣过费的票的名单，不是消息。

## 顺序与上限

先删存放处、再删记录：存放处连不上整轮停，记录都在，明天再来（平时删附件是反过来的）。删之前锁住重判。每站每天最多 200 份、60 秒。

## DMS 照片原来为什么删不掉

规矩本来就是 7 天，但只在下一次有人上传时顺手删、只看目录里前 200 个；没人上传就一直留着。天数没改。

## 已知缺口

- 传到存放处、页面没来确认就关掉的字节，库里没有记录，清理看不到。要清得在存放处列出来对账，这次没做。
- 删对话时提醒（`Pearnly Assistant Notice`）只解除关联，行留着防重复提醒；控制面的转发登记也留着（只有编号）。
