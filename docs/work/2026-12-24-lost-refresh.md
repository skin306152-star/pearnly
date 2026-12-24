# 回执到时上一趟收尾正在跑，新排的被当重复丢掉（D-93，12-24）

分支 `pearnly/d93-lost-wakeup-1224`，底为 `pearnly/unknown-one-way-1224`（同改 `express_operator/feed.py`、`tasks.py`；函数不重叠）。

## 现象与定因
- 流程 `cc.operator.left` 电脑宽度红一次（1060f06ab）：写账件已成功，任务那一行仍是排队，页面停在「等电脑空闲」，刷新也不变。
- 实验栈日志：13:13:11.720–13:13:15.789 一趟 `feed.refresh` 在跑；13:13:15.080「Not queueing job …pearnly-operator-feed… because it is in queue already」。
  框架的 `deduplicate` 把**在跑**的同名任务也当重复；在跑的那趟读的是回执之前的状态，之后没有人再叫它。
- 还有一个更窄的口子：叫的时候上一件还排着、在本次提交之前开跑，读到的也是旧状态。

## 改法
- 共用层加 `transaction/queue.enqueue_latest`：提交之后才看同名的；还排着的不重排，在跑的另排一趟，多次变动也只多一趟。
- 两趟可能同时在跑：代录收尾按任务加锁、撞冲突按当前状态重来；对话用量按累计数覆盖写，读到写完加一把按会话的锁，旧数不盖新数；
  账套资料落库与账套名单重算在线上走单进程的 `erp_masters` 道，不会同时跑。

## 同类核对
「丢」= 同名任务在跑时又来一次变动，这次没排上，在跑的那趟又读不到它。

| 处 | 结论 | 依据 |
| --- | --- | --- |
| `express_operator/feed.receipt`（两产品代录回执） | 一起修 | 就是 D-93，没有定时兜底 |
| `express_operator/tasks.wake_waiting`（等电脑的单叫醒） | 一起修 | 与上一条同一个任务名；Cowork 只在电脑读到资料时叫一次 |
| `assistant/usage.request`（CC 对话用量） | 一起修 | 下一轮会补，对话最后一轮丢了就少记 |
| `express/live.request_done` → `masters.store`（非现用账套资料） | 一起修 | 没有定时兜底，等到下次写账准备才取 |
| `express/companies.books_changed` → `announce`（账套名单变了） | 一起修 | 要等名单再变或缓存 6 小时到期 |
| `line._refresh_language_later`（LINE 手机语言） | 不受影响 | 参数和要读的都是同一件事，在跑的那趟就是答案；一小时后再问 |
| `express/live.touch` → `check`（用时再核） | 不受影响 | 只请电脑看一眼标记，120 秒内本来只排一次，另有每 10 分钟核 |
| `mrerp/choices.request_read`、`mrerp/catalog.refresh`、Cowork `mrerp_menu_reader.dispatch`（人点读 MR.ERP） | 有意不改 | 在跑的那趟就是去读此刻的 MR.ERP；再排一趟会多登录一次、可能踢掉会计。没读成页面写明，可再点 |
| Cowork `mrerp_warm.warm_soon` | 有意不改 | 顺手核，120 秒一次、不登录 |
| DMS `change_sync._request_aux_refresh`（客户组小表） | 不受影响 | 凌晨全量照读 |
| 引导卡分支的 `guide/feeding.queue`、`tasks.hand_on` | 不受影响 | 在跑的那趟每份重读一次；没交完的每分钟再排 |

直接写 `deduplicate=True` 的其余 34 处：11-28 逐处分过类（共享笔记「已知问题与结论」），任务名每次不同，或有每分钟 / 每小时 / 下一条消息兜底；
对话引擎回调 `assistant/webhook` 由推送线程与重开对话补执行。本次未改。

## 测试
- `tests/test_enqueue_latest.py`：在跑时变动、提交前开跑、多次变动只多一趟、两趟同时在跑、回滚不排、以叫它的人的身份跑；旧排法照样会丢也留一条。接进 Development checks。
