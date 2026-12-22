# CC 发版矩阵：回归格搬到 GitHub 的 Windows 机器

- 基线：`babad91e8`。分支 `pearnly/cc-matrix-ci-7744be`。只动检查脚本与工作流，不动产品代码。
- 前置评估：[2026-12-14 评估](2026-12-14-cc-matrix-on-hosted-windows-评估.md)。本次只做其中的 A 类 65 格；BIGA 的计量上托管要改 ADR-029 的门槛定义，没做。
- 范围：127 格里的 65 格（small 17、b62 17、nlt68 17、multi_wh 14）。BIGA 51、只读 9、后台补齐 1、两台同写 1，共 62 格留在测试机。
- 语料是客户账套副本：逐本加密后才离开本机，放私有存储；日志只有类型与计数；逐本结果加密后作产物、留 1 天；工作流只手动触发；机器上出异常只打异常类型。这几条由 `tests/test_express_matrix_ci.py` 守住。

## 跑法（语料与密钥就位后）

1. 产品代码冻结后，在发版提交上手动触发 `CC matrix regression`（只能手动触发，所以工作流文件要先在 main 上）。
2. 12 份都结束后下载产物，在本机合并：

       python3 scripts/express-matrix-ci.py merge --corpus-manifest <manifest.bin> --key-file <密钥> --out <结果目录> shard-*.bin

   少一条、重一条、源码树或语料不一致都不写结果。工作流是绿的只说明结果收齐，不代表格子通过。
3. 记进登记表并核对：

       python3 scripts/express-matrix.py record --suite small --tree <哈希> --summary <结果目录>/summary-small.log
       python3 scripts/express-matrix.py record --suite b62 --tree <哈希> --summary <结果目录>/summary-b62.log
       python3 scripts/express-matrix.py record --suite nlt68 --tree <哈希> --summary <结果目录>/summary-nlt68.log
       python3 scripts/express-matrix.py record --suite multi_wh --tree <哈希> --results <结果目录>/*-books62.jsonl --books <多仓名单>
       python3 scripts/express-matrix.py check

## 失败时回到测试机

- 个别份没收齐（机器中断、下载失败）：在 GitHub 上只重跑那一份，再合并。
- 整体跑不了：测试机2 的语料与 `intreg` 脚本保留不动，照原来的 6 路跑；输出同名同格式，从第 3 步接着做。
- 某格是红的：先在测试机2 上对那一类、那一本单跑一次，两边都红才按产品问题查；只有一边红，按环境差异查，不改判定。

## 状态

| 项 | 状态 |
|---|---|
| 切分、合并、比对的单元测试 | 见 `tests/test_express_matrix_ci.py` |
| 托管机器能不能起写账程序 | 见合入小表（自检任务） |
| 真账套上逐格与测试机一致、总耗时实测 | 没做：等语料就位、工作流合入后手动触发 |
