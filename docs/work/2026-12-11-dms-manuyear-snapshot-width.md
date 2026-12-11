# DMS LINE 订车：主档有年份的车型仍被问生产年份（会话快照行宽）

- 分支 `pearnly/dms-manuyear-ask-fix-2913c1`，工作树 `/Users/skin/pearnly/.claude/worktrees/write-while-open-integration-e38558`，基线 `2c8e640ac`（origin/main）。
- 上一版：[问一次生产年份](2026-12-10-dms-ask-manuyear.md)，随 [release-20261210-1248](2026-12-10-release-20261210-1248.md) 上线。

## 现象（12-11 ris 生产）

所有车型都被问年份，包括主档有年份的（VUF30、VUA30 主档 2026）。URD10 员工填 2027，推送的是主档的 2025。
推送一直取主档年份，没有建错单，Error Log 为 0。

## 根因

- LINE 逐问各步读的是会话快照（`build_snapshot` → `snapshot_rows`），`master_contract._compact` 把每类主档只留前 N 列。
- `_ROW_WIDTHS` 只登记了 `company_banks: 5`，车型行只剩 `[id, code, name]`；`car_manuyear` 读第 13 列永远是空，所以每个车型都问。
- 老产品（线上基准 `501589f0`）是 `{"company_banks": 5, "cars": 17}`，迁移时漏了 `cars`。
- 推送与确认复核读的是共享目录的完整行，所以单据本身没错。
- 单测直接把完整行喂给 `_pick_car`，绕过了裁剪，没发现。

## 同类排查（读会话快照行第 N 列的全部位置）

| 主档 | 读取方 | 最高列 | 原快照列数 | 结论 |
| --- | --- | --- | --- | --- |
| 车型 `cars` | `car_manuyear`（问不问年份） | 13 | 3 | **同病**，本次修 |
| 车型 `cars` | `booking_car_details.rows`（确认卡车型规格：品牌/类型/说明/等级/变速箱/年份/发动机/价格） | 16 | 3 | **同病**：规格卡一直是空的（年份行只在员工手填时出现），本次一起修 |
| 车型 `cars` | `car_label` / `car_display` / `car_matches` / `row_name` | 2 | 3 | 无问题 |
| 收款账户 `company_banks` | `company_bank_label`、`company_bank_payment_extra`（账号/分行） | 4 | 5 | 无问题 |
| 支票/现金支票/刷卡银行 `cheque_banks` / `cashier_banks` / `card_banks` | 选银行按钮用 `company_bank_label`（含账号/分行） | 4 | 3 | **同病**（轻）：按钮少显示账号/分行；本次与收款账户同宽 5 列 |
| 地点 / 付款条件 / 代办登记 | `row_name` | 2 | 3 | 无问题 |
| 颜色 `paints`（颜色快照） | `row_name` / `norm_row` | 2 | 3 | 无问题 |
| 顾问（员工）`advisors` | 不进会话快照，确认时读实时行 | — | — | 无关 |
| LINE 其它菜单（客户、查询、盘点） | 不读这份快照 | — | — | 无关 |
| 网页编辑页 `booking_edit` | 只存快照，下拉读实时行 | — | — | 无关 |

## 改动

| 位置 | 改动 |
| --- | --- |
| `masters/master_rows.py` | 加 `ROW_LEAD`、`CAR_MANUYEAR_COLUMN`、`CAR_DETAIL_COLUMNS`（从规格卡搬来）、`CAR_ROW_WIDTH`（= 所有读取列的最大值 + 1，现在是 17） |
| `masters/company_banks.py` | 加 `BANK_ROW_WIDTH = 5`，`normalize_company_bank_rows` 同用 |
| `masters/master_contract.py` | `_ROW_WIDTHS` 按上述常量登记 cars、收款账户与三类渠道银行；新增 `snapshot_row_width(key)`；渠道银行与颜色快照也走它 |
| `booking/booking_car_details.py` | 列号改用 `CAR_DETAIL_COLUMNS`（与快照宽度同一份定义） |
| `tests/test_dms_snapshot_row_widths.py`（新，进 `check-dms-offline.py`） | 机器检查：①每个登记的读取函数在“记录读到第几列”的行上跑，最高列必须小于快照宽度；②快照行与完整行读出结果一致；③读会话快照的文件钉成清单，新增读取方不登记就报红 |
| `tests/test_dms_recording_fixes.py` | 年份用例改走真实路径（共享目录 → `build_snapshot` → `snapshot_rows` → `_pick_car`）；补：有年份直接进选颜色且不留手填年份、快照保留年份列、规格卡读到品牌/价格；渠道银行行 5 列 |
| `scripts/sample-verify-dms-client.py` | 补：主档 2026、会话里有员工填的 2027 → 推送 2026 |

旧代码下新用例 5 条变红（与生产现象一致），新代码全绿。

## 版本哈希与进行中的会话

快照 `version` 是行内容哈希，加宽后所有快照的哈希都会变。它只被记进 `master_validation` 与订车台账，**没有任何地方拿新旧版本比对**；
每一步 `booking_qa_sync._snapshot` 都从共享目录重建快照并覆盖会话，确认时 `reconcile` 再按实时主档复核。
所以部署后进行中的会话是**平滑过渡**：下一步自动换成宽行，不重问、不回退、不多一次校验（停在确认卡、快照仍是 3 列的，规格比对跳过，见下节）。
已经停在“问年份”那一步的人（主档其实有年份）：填完照常往下走，推送仍取主档年份。

## 问年份文案改写（用户确认，并入本次上线）

主线总表「DMS 问生产年份文案改写」一节原文（`~/pearnly-devtools/主线总表.md`）：

> ## DMS 问生产年份文案改写（用户 12-10 已确认文案；12-11 并入 dms-manuyear-fix 今晚上线）
> - 位置：apps/pearnly_dms/pearnly_dms/i18n/messages.tsv 的 dms.card.qa.TXT_ASK_MANUYEAR（输入不合格重问时也用这一句）
> - 现在的文案：生产年份 — 请输入 4 位数字
> - 改成：
>   - 中：该车型主档缺少生产年份，请输入生产年份（4 位数字，如 2025）
>   - 泰：ข้อมูลรุ่นรถนี้ไม่มีปีที่ผลิต กรุณาพิมพ์ปีที่ผลิต (ตัวเลข 4 หลัก เช่น 2568)
>   - 英：This model has no model year in its master data. Type the model year (4 digits, e.g. 2025)
>   - 日：この車種のマスタに年式がありません。年式を入力してください（4 桁、例：2025）
> - 施工时按改已有文案的流程登记 copy-approved.tsv
> - 12-11 用户改短，以此为准：中「该车型缺少生产年份，请输入生产年份」；泰「รุ่นรถนี้ไม่มีปีที่ผลิต กรุณาพิมพ์ปีที่ผลิต」；英「This model has no model year. Type the model year.」；日「この車種には年式がありません。年式を入力してください。」

12-10 那版被 12-11 用户改短的版本替代；同日用户先补上例子（「该车型缺少生产年份，请输入生产年份（例如：2026）」），又再改短，**以下面这一版为准（最终版，用户 12-11 定，主会话转达；之前几版作废）**：

| 键 | 中文 | ไทย | English | 日本語 |
| --- | --- | --- | --- | --- |
| `dms.card.qa.TXT_ASK_MANUYEAR` | 该车型缺少生产年份，请输入（例如：2026） | รุ่นรถนี้ไม่มีปีที่ผลิต กรุณาพิมพ์ (เช่น 2569) | This model has no model year. Type it (e.g. 2026) | この車種には年式がありません。入力してください（例：2026） |

泰文例子写佛历 2569（员工习惯佛历，系统自动换算公历），其余三种写公历 2026。原文案：生产年份 — 请输入 4 位数字。
输入不合格重问也用这一句（`_on_manuyear` 原步重发 `manuyear`）。

## 补齐迁移漏掉的「车型规格变化」复核（主会话 12-11 批：只在确认路径上就并入）

- 老产品 `501589f0` `reconcile`：选中车型的快照行与实时行按 17 列比对，不同就记 `car_details` 变化。新仓迁移时漏了（当时快照只有 3 列，比了也没用）。
- 范围：只在 LINE 订车确认这一条路——`booking_flow` → `book_in_session` → `local_preflight` → `reconcile`；结果 `changed` 时
  `_resume_after_master_change` 重发确认卡（沿用已有提示 `TXT_MASTER_CHANGED`，规格显示新值），再确认一次就过。不碰推送、网页编辑页和其它入口，没有新文案。
- 实现：`master_contract._car_details_change`，宽度用 `CAR_ROW_WIDTH`。
- **有意的不同**：会话快照里没有这台车（含没有快照）或是本次修复前存的 3 列旧快照，没有规格可比，不当成变化（老产品会判变化）。候选检查 `test-dms-snapshot-consumers.py` 的订车夹具就是没有快照的会话，按老口径会被判「有变化」。部署时正停在确认卡的人因此不会多确认一次、也不会看到误导的「主档有变化」。
- 测试：`test_the_confirm_check_notices_changed_car_details`（不变 → ok；价格变 → changed 且只记 car_details、卡片显示新值；重发后再确认 → ok；3 列旧快照、没有快照 → ok）。

## 检查

（见下方补记）
