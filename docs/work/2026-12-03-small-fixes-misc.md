# 2026-12-03 三件小修（产品地图闸门 / DMS 预览卡规格 / CC 桌面版重复启动）

分支 `pearnly/small-fixes-misc`，基线 `origin/main` 5409d7603。三件互不相关，来源都是共享笔记「已知问题与结论.md」里已记的现象。

## 1. 产品地图闸门只认本次的真机记录

- 现象：12-02 拼车窗口，一次改动碰到了带旧真机记录的 `docs/work/` 文件，文件里原本就有的「通过」被闸门当成本次的真机记录放行。
- 根因：`scripts/check-product-map.py` 的 `enforce_hits` 读改到的记录文件全文，不区分新旧行；也不比记录日期与代码改动先后。
- 修法：新增 `added_lines`（记录文件相对分叉点新加的行，新文件按整份）与 `last_touched`（这一行入口文件在本分支最后一次改动的作者日期）；`enforce_hits` 只看新加的行，记录日期早于入口文件最后改动的判「真机记录早于改动」。传 `--files` 时不取分叉点，行为同以前。
- 测试：`tests/test_check_product_map.py` 新增用例（旧行不算、记录早于改动不算、同一天算、临时仓库里真实 git 的新增行与作者日期）。
- 未验证：无（纯离线闸门）。

## 2. DMS LINE 订车预览卡车型规格为空

- 现象：11-23 dms-line-gifts 记录，LINE 订车选车后预览卡的车型规格几行一直不出。
- 根因：会话快照里车型行只留前 3 列（`master_contract._compact`，够比对与按钮），`booking_car_details.rows` 从快照取规格列取不到。
- 修法：选车时（`booking_qa._pick_car`）用 `booking_qa_sync.car_spec` 从本地完整主档取那一行前 17 列存到 `answers.car.spec`；`booking_car_details.rows` 先读它，没有再回落快照。主档读不到回空，不影响选车。
- 测试：`tests/test_dms_car_spec.py`，已登记进 `scripts/check-dms-offline.py`。
- 未验证：待真机——DMS-TEST 官方号订车，选车后看预览卡规格行是否出值。

## 3. CC 桌面版再打开一次时多弹「已在运行」框

- 现象：11-11 日志，CC 桌面版已在运行时再双击图标，原窗口出来了，第二个进程却弹「已在运行」框、30 秒没退出。
- 根因：`companion/src/companion/instance_channel.py` 的 `ask_running_to_show` 写出「show」后，在跑的那个读到即断开；Windows 命名管道上这时 `waitForBytesWritten` 可能回 False（数据其实已送到），于是判交接失败、弹框。
- 修法：写出即算交接：`waitForBytesWritten(...) or bytesToWrite() == 0`。
- 测试：`companion/tests/test_instance_channel.py`。
- 未验证：待真机——随下一版 CC 桌面版正式版发，在测试机上 CC 已开着时双击图标再开一次，确认不弹框、第二个进程立即退出。

## 状态

本地提交，未推送、未合并、未部署。
