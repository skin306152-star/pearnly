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
| M37 DMS 相似、同名客户 | 只列 4 位 | 12 位（LINE 按钮上限），更多时末行「另有 N 项」 | `line/cards.py` | `test_dms_candidates_listed` |
| M39 手机盘点页 | 打开 30 分钟就失效 | 在用就续期，停下 30 分钟才失效；从打开算起最长 12 小时 | `inventory/line_mobile.py` | `test_line_stocktake_ticket` |
| M10 LINE 收款列发票 | 只取前 50 张，不说还有，打第 51 张的单号也对不上 | 卡片仍列 50 张（LINE 一条最多约 50KB），末行「另有 N 项」；全部未收发票都能打单号勾上，勾上的一定列出来。一笔最多 50 张不动，勾第 51 张当场说 | `integrations/line_collection.py` | `test_erp_collection_line` |
| M28 月结台账、回读差异 | 台账只给前 200 条异常；回读差异只存前 200 行 | 全部给、全部存；页面一组先露几条、「显示更多」（同第一批 H8） | `companies/ledger.py` | `test_cowork_companies`、`test_cowork_readback` |
| M30 记住现用账套后接着判 | 只从最早 500 张里判 50 张，其余照旧停着 | 人在等的这一次判前 50 张、最多 20 秒，其余交后台判完；CC 会说还有的在后台处理 | `assistant/pending_api.py` | `test_cowork_companies` |
| M34 对账份数 | 超过 200 份回「请上传两份文件」 | 上限保留、写明理由；超过时说「每次对账最多 200 份文件」 | `recon_center/jobs.py` | `test_cowork_recon_failure_text` |
| M42 部署停后台 | 主档同步、对账也只等 660 秒 | 这两个后台在关站之前先收，给 15 分钟；到时仍在跑就停，部署记录写一句，起来后自动重做 | `activate-product.sh` | `test-activate-product` |
| M45 上传上限 | 40MB | 44MB（甲骨文原件服务请求体 60MB 是硬限）。网页、LINE、CC 对话、代录同一个数 | `originals/rules.py` | `test_upload_limits` |
| M43 列表筛选 | 第 21 条起丢掉 | 不限条数 | `desk/list_filters.py` | `test_list_filters` |

## 同类核对

- LINE 取原件：收单（ERP、Cowork）、收款凭证、DMS 身份证与附件都走 `line.download_message_content`，一处改完；DMS 自己那份重取并了进来。
- LINE 按行追问：ERP、Cowork 两个产品同用 `labels.fit_lines`。共用出题器一次最多列 12 个，不会超长。
- 「列不下时说还有多少」：LINE 上统一用原有的那一句「另有 N 项」、同一个函数 `labels.more`——票卡明细（ERP、Cowork）、按行追问、DMS 候选客户、
  收款发票四处。识别排着的票另有「还有 N 张」+【继续】，那是能点的翻页，原来就有，没动。
- 台账、回读：同第一批 H8 的给法（全部给，页面先露几条、「显示更多」）；待处理是翻页取全（H6），没有第三种。
- 上传：CC 桌面版从文件夹取一份仍是 40MB，随下一版桌面版放宽（主会话 12-22 定）。
- LINE「选一个」：ERP、Cowork 早已是 12 位，DMS 这次对齐，测试守住同一个数。
- 列表筛选：三个产品的列表页同用一处。不认识的条件仍然不算数：同一份条件会交给两张表各取各的字段（销售单与收银小票），改成报错会误伤。
- DMS 编辑页的票据也是 30 分钟：那是填一张表，停留半小时以上少见，过期不丢已保存的资料，没改。
- 预扣税：增值税草稿没有逐行改动的入口，没有同类上限。

## 部署清单（M45）

1. 先把 `infrastructure/production/provision-agent.py`、`scripts/production/refresh-tenant-nginx.py` 随新版部署目录放到服务器，**激活任何产品之前**跑一次
   `python3 /opt/pearnly/deploy/scripts/production/refresh-tenant-nginx.py`：全部租户站的请求体上限由 41m 改成 45m，`nginx -t` 不过会全部还原。
2. 再照常激活三个产品（激活时会再跑一遍，幂等；Frappe 的 `max_file_size` 也在激活时改成 45MB）。
3. 上线后 `deploy-readback.sh` 会逐租户核对 nginx 与三个产品的上限，并对测试租户各交一份 44MB 的文件（不登录，应回 403，不是 413）。
新开户走同一个模板，自动是 45m。M42 没有额外步骤：激活 ERP、Cowork 时可能多等，最多 15 分钟，等的时候站点照常开着。

## 没进这一批

- M23 的 ERP 出入库一半：真实栏长不用再上网页量，11-19 读 MR.ERP 源码已定——单号最多 18 字、备注每格 50 字、共三格
  （`mrerp/push/xlsx/stock.py`、`push/stock_form.py`，写明出处，超长生成前就拦）。我方单号 `STE-年-五位` 14 字，碰不到。只剩备注超过 50 字时
  后半段不说就截掉：改成接着写进空着的备注 2。`mrerp/stock.py` 正被 ERP 部门窗口改，等它进来再改。
- M20 等云端两个窗口的分支进集成后再改；M11 等用服务器上的 Express 实测。

## 真机

要在测试官方号走（与第一批真机同一趟，由主会话排）：
1. 收款：找一位未收发票超过 50 张的客户，卡片末页写「另有 N 项」，打一张没列出来的单号能勾上。
2. 手机盘点：打开后停 31 分钟再保存，应请重新从 LINE 打开；一直在用则超过 30 分钟仍能保存。
3. 连发 5 张票照片，都收得到、都出卡。

真机记录 | cowork.line.postback.cowork_save | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | cowork.line.postback.cowork_cancel | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | cowork.line.postback.precheck | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | erp.line.postback.erp_save | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | erp.line.postback.erp_cancel | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | erp.line.postback.erp_item | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | erp.line.postback.precheck | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要三星 LINE 的原生相机，等拼车窗口安排
真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，做时连带看停下 31 分钟才要重新打开，等拼车窗口安排
真机记录 | dms.line.menu.manual | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：只因共用的 LINE 传输层改了取原件一段才命中，等拼车窗口安排
真机记录 | erp.line.menu.manual | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
真机记录 | dms.line.stock-report | 2026-12-22 | 972c73dcb | 未上真机 | 没测到：要真 LINE 官方号与三星，等拼车窗口安排
