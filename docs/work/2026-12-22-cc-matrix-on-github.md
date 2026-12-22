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

       # <哈希> 照抄 merge 最后一行打印的 companion/src，不手填
       python3 scripts/express-matrix.py record --suite small --tree <哈希> --summary <结果目录>/summary-small.log
       python3 scripts/express-matrix.py record --suite b62 --tree <哈希> --summary <结果目录>/summary-b62.log
       python3 scripts/express-matrix.py record --suite nlt68 --tree <哈希> --summary <结果目录>/summary-nlt68.log
       python3 scripts/express-matrix.py record --suite multi_wh --tree <哈希> --results <结果目录>/*-books62.jsonl --books <多仓名单>
       python3 scripts/express-matrix.py check

## 失败时回到测试机

- 个别份没收齐（机器中断、下载失败）：在 GitHub 上只重跑那一份，再合并。
- 整体跑不了：测试机2 的语料与 `intreg` 脚本保留不动，照原来的 6 路跑；输出同名同格式，从第 3 步接着做。
- 某格是红的：先在测试机2 上对那一类、那一本单跑一次，两边都红才按产品问题查；只有一边红，按环境差异查，不改判定。

## 结果（2026-12-22，运行 51001792288，`companion/src` ea80d4a330dd）

| 项 | 实测 |
|---|---|
| 逐条比对 | 与 12-20 测试机2 的原始结果比 1836 条（17 类 × 108 本）：状态、原因、单号、CALSTA、读取计量全部相同，0 差异 |
| 逐格 | 65 格全过，明细与登记表相同；预期拒写的 14 条两边原因也相同 |
| 总耗时 | 32 分钟（其中 3 份因机器不够排队约 9 分钟）；单份 12–26 分钟，下载解密约 3 分钟。测试机上是 4 小时 44 分 |
| 公开日志与产物 | 账套名、单号、泰文、解密钥都没有命中；产物只有 12 个加密件，次日过期 |

- 第一次运行 50997996331 在下载前就停了：只读密钥两项的名字在、值是空的。现在缺值会直接报出是哪一项。
- 主会话 12-22 定：从 1.12.51 起 65 格在 GitHub 跑，62 格与退回演练仍在两台测试机，两边同时进行；GitHub 跑不成就整套退回测试机，不少跑。首次正式用时记下整套实际耗时，替掉「约 2 小时」的估算。
- 发版关卡认这份结果：把 65 格换成这次运行 `record` 出来的，`release-preflight.py --matrix-results` 判 127/127 已满足。
- 语料固定在 12-22 这一份；测试机上的语料变了要重新 `pack` 上传，并更新 `CC_MATRIX_CORPUS`。
