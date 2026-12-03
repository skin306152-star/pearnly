# 照写全路径集成（Express 开着窗口也照写，2026-12-04）

用户 12-03 晚定：CC 直写本地 / 云端 Express 的全部路径都要「Express 开着窗口也照写」，本批一起上，不能比旧写法慢、不能降质量。
做法：A 层「记录式写入」（`companion/src/companion/shared_write.py`）+ 各类单据改走记录器，整体一次进 main。

## 组成（集成分支 `pearnly/write-while-open-integration`，按这个顺序摘）

| 段 | 来源 | 内容 |
|---|---|---|
| A | `pearnly/write-while-open-core` | 记录器 / `commit`（写前探独占 → APPLY → 读回不符按撤销日志撤回 → 写后借贷核对）、`W.recording` 上下文 + `W.pending`、Delete、机器闸、通用回归框架；含分支二与收款提速 |
| W5 | `pearnly/shared-write-masters-*` | 主档与附属（product_master / master_create / dbf_detail / dbf_remarks / 代录建主档） |
| W1 | `pearnly/shared-write-purchase-*` | 进货 RR / HP；dbf_writer 共用旧件（备份 / 拷回 / 整表重建）删除 |
| W4 | `pearnly/shared-write-stock-*` | 库存单 OU / JU / TK、调拨 RL、作废 |
| W3 | `pearnly/shared-write-refund-*` | 退货日汇总 SR（含跨年复制客户档） |
| W2 | `pearnly/shared-write-sales-*` | 销货 IV / HS、收银日汇总凭证、库存结存 |
| 收尾 | 集成窗口 | worker 不再写前探共享占用（`busy_tables` 删）、不再批末重建主档索引（`IndexBatch` 删，领取恒报空 `index_pending`）；机器闸零容忍（无基线）；`glbal_mark.mark`、`cdx_reindex.reindex` 删；架构文档「直写 Express 一律走记录式写入」一节；共用件登记补 shared_write / account_lock / dbf_remarks |
| 分支一 | `pearnly/nlt-write-timeout`（并入，不单独进 main） | 保留：同一张单连续第 20 次「等账套」转人工（`ACCOUNT_BUSY_TOO_LONG`），直写期间旁路刷新存活时标（上限 30 分钟）；删掉：「重建索引超时不当占用」（照写后不再重建索引） |

## 独占检测保留

`commit` 写前探 `account_lock.exclusive_tables`：Express 重算 / 期末 / 重建索引 / PACK 独占打开 → `W.Busy` → 「等账套」，一个字节不动；
同一张单连续第 20 次转人工。Express 单据窗口共享打开照写。

## A 层 12-04 修的缺陷

- 开发执行器 Swap 写字符栏没右对齐（W4 报，STTRN.NXTSEQ）；撤回改为写回写前整行原字节。
- 真 runner 把「空数字值」写成 0：追加时 None 数字栏不进清单；runner 比对后改 / 撤回时数字栏值为空按字节写空格
  （作废 GLJNLIT.AMOUNT、跨年复制客户档的空 TAXRAT）。runner 重编：1,274,377 字节、sha256 前缀 `c1616562d59b36ae`。

## 验证

- companion 全量单测、本机闸门（与 Development checks 同名）：结果见交付说明（绑定 SHA）。
- 测试机2 真 runner 插件回归（`scripts/express-shared-write-regression.py --type <类型>`，四项：新旧逐字节、索引 = 整表重建、强制读回撤回、CALSTA），
  账套：3 本（TEST / TEST 备份 / NLTTEST 副本）、真 Express CDX 4 本（69EXP\TEST、TEST2、NLTTEST、70EXP\test，带 FOR .NOT.DELETED()）、100 套 T 账套副本。
- 分支一真机（测试机1，12-04 01:07，窗口5 接手 2）：脚本模拟占 69EXP\TEST，第 20 次转人工 `ACCOUNT_BUSY_TOO_LONG`，没有写出 RE；
  原因正式句因 ERP 车没有该分支服务端词条未验（本集成已带词条）。
- 两台同时存（测试机1 + 测试机2）、Express 重算期间写：见交付说明。
