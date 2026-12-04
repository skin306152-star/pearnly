# DMS 客户差异比较统一归一（12-04）

分支 `pearnly/dms-diff-normalize`，基线 `origin/main` fbd57dc79。主会话 12-04 定：只修门牌号假差异，公司名义入口、改名被当地址、客户 16105 名称都不处理。

## 现象（生产只读证据）
ris 12-04 16:06：销售新建客户时 DMS 已有同税号客户 16105（DMS 网页端手建，门牌存成 `"300/26 "` 带尾空格）。
「撞上已有客户」那张差异卡报了「บ้านเลขที่ 300/26 → 300/26」。证据：Push Log PL-2026-00283 的 `customer_conflict.current.house_no`。
排查全文在主会话共享笔记 `DMS-公司名义订车卡住-排查-1204.md`。

## 根因与修法
查重命中路（`intake.customer_diff`）早已归一（空格、泰文数字、电话连字符）；以下几处还在原样比较字符串：

| 位置 | 用途 |
|---|---|
| `intake/review.py` `build()` | 建档撞上已有客户的差异卡（本次现象） |
| `intake/flow.py` `_publish_review` 认领分支 | 相似候选里认领后，卡上补列 DMS 空项 |
| `editor/booking_edit.py` `save()` 两处 | 订车编辑页判断客户资料改没改、改了哪些（编辑页提交会 strip，DMS 原值带空格就被当成改了） |
| `booking/service.py` 订车写客户前 | 没有 `customer_changes` 时按基线挑要写的字段 |

归一函数只留一份：`contracts/customer_merge.comparable()` / `same()` / `edited()`（纯函数，复用 `id_validate` 的泰文数字表；证号去分隔符，phone / tel_work / tel_home 按数字）。`customer_diff` 改为调用 `comparable()`，`review.changed_fields()` 供撞档卡与认领卡共用，订车编辑页的「改没改、改了哪些」调用 `edited()`。
只改比较，不改写入值；差异卡上仍按原样显示新旧值。

**没改**：`contracts/customer_merge.merge()`（写入层三方合并，决定写什么和冲突），改它会改写入语义，不在本次范围。

## 验证
- 新增 `tests/test_dms_customer_diff_normalize.py`（零 IO，已登记进 `scripts/check-dms-offline.py`）：尾空格、连续空格、泰文数字、电话连字符、证号分隔符在撞档卡与查重命中两条路都不报差异；真不同仍报；认领补空项照列。改前跑同一份测试失败，改后通过。
- `python3 scripts/check-architecture.py`：PASS；`python3 scripts/check-dms-offline.py`：通过。
- 生产镜像（本机 eeaa9170c168，挂本分支源码）：`test-dms-intake-queue.py` 33 OK、`test-dms-line-runtime.py` 74 OK、`test-dms-snapshot-consumers.py` 25 OK、`test_dms_booking_customer_gapfill.py` 29 OK、`test_line_liff.py` 13 OK。
- `test-dms-customer-write-flow.py` 在 origin/main 上同样 2 失败 4 报错（不在任何 CI 道，见 10-05、10-29 记录），与本次无关。
- code-review（medium）：无本分支引入的阻塞问题；已采纳两条小项（订车编辑比较收成 `edited()` 并补测、电话类字段一并按数字比）。既有问题记入下方。
- 全闸门结果见交付说明。

## 已知问题（未改）
- `customer_merge.merge()` 的冲突判断仍原样比较：DMS 现值带尾空格、基线不带时，订车写客户前可能报一条「300/26 → 300/26」的变更提示。属写入层三方合并，改它会改写入语义；生产未见现象，按「DMS 只修实际问题」先不动。
- 订车编辑页只改电话 / 证号的写法（加减连字符）不再算改动，不会写回 DMS。

## 连带回归（check-impact：命中共用件无，只改到调用方）
| 入口 | 结果 |
|---|---|
| `dms.line.chat` | 没测到（只改差异比较；离线回归覆盖撞档卡、认领卡、订车编辑；不部署、随下一批，测试机真机由主会话排） |
| `dms.line.binding` | 没测到（同上；本次未碰绑定代码） |
| `dms.execution` | 没测到（同上） |
