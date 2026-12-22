# 写死的限制整改 · 第二批（2026-12-22 晚）

分批表：`docs/work/2026-12-14-limits-audit.md`，第一批：`2026-12-22-limits-batch1.md`。这一批取中级条目里只动服务端与网页、且不碰在改分支的。
分支 `pearnly/limits-batch2-1222-2b2516`，起点 `a36821365`（第一批集成分支头）。口径（用户 12-14）：上限要有必要理由并写在定义处；超出时
分批续做或明说，不许悄悄截断。

## 逐条

| 条 | 原限制 | 新做法 | 理由写在 | 测试 |
|---|---|---|---|---|
| M7 CC 看到的明细 | Cowork 只给前 30 行，不说总数 | 列不全时带 `items_total`（ERP 早有 `lines_total`） | `assistant/tools.py` | `test_cowork_assistant_tools` |
| M26 长的一轮对话 | 满 15 分钟就不再推送、不再执行工具；整轮只重接 3 次 | 15 分钟没有任何事件才收线；收到过事件，断线重接的次数重新数 | `assistant/relay.py` | `test_assistant` |
| M33 预扣税草稿 | 改动 200 处、记所得类型 50 个、删草稿 50 份，多出的不处理也不说 | 去掉，全部处理 | — | `test_cowork_tax_service` |
| M35 LINE 取原件 | 断一次就叫人重发 | 断线、超时、5xx 自动再取两次，约两分钟内；过期、无权、过大不再取 | `line.py` | `test_core_line_token` |
| M36 LINE 按行追问 | 行数太多时整条超过 5000 字，发不出去，卡片也不出 | 装得下几行列几行，末行写「另有 N 项」；逐项选择仍一行一行问到 | `line_ui/labels.py` | `test_core_line_pick` |
| M37 DMS 相似、同名客户 | 只列 4 位 | 12 位（LINE 按钮上限），更多时写「仅列出前 12 位」 | `line/cards.py` | `test_dms_candidates_listed` |
| M39 手机盘点页 | 打开 30 分钟就失效 | 在用就续期，停下 30 分钟才失效；从打开算起最长 12 小时 | `inventory/line_mobile.py` | `test_line_stocktake_ticket` |
| M43 列表筛选 | 第 21 条起丢掉 | 不限条数 | `desk/list_filters.py` | `test_list_filters` |

## 同类核对

- LINE 取原件：收单（ERP、Cowork）、收款凭证、DMS 身份证与附件都走 `line.download_message_content`，一处改完；DMS 自己那份重取并了进来。
- LINE 按行追问：ERP、Cowork 两个产品同用 `labels.fit_lines`。共用出题器一次最多列 12 个，不会超长。
- LINE「选一个」：ERP、Cowork 早已是 12 位，DMS 这次对齐，测试守住同一个数。
- 列表筛选：三个产品的列表页同用一处。不认识的条件仍然不算数：同一份条件会交给两张表各取各的字段（销售单与收银小票），改成报错会误伤。
- DMS 编辑页的票据也是 30 分钟：那是填一张表，停留半小时以上少见，过期不丢已保存的资料，没改。
- 预扣税：增值税草稿没有逐行改动的入口，没有同类上限。
