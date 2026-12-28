# cdx_reindex_runner —— Express CDX 后台重建器(Harbour DBFCDX)

`companion/cdx_reindex.py` 驱动这个原生 exe,在写完 DBF 后后台重建 Express 账套的结构化
CDX 索引并按 Express 自己的索引 key 回查,等价 PACK/Reindex 的索引效果,但不开 Express、
不需用户值守。预编译 `cdx_reindex_runner.exe` 随仓库提交,`release.ps1` 直接拷进 dist 打包。

## ★ 必须 GTNUL 编译

默认 GTWIN(Windows console 驱动)在 companion 后台**无控制台子进程**里启动即 **hang 死**
(抓不到控制台)。必须用 **GTNUL**(无终端)编译。这是真机踩过的坑,改了重编务必保持。

## 重建步骤

工具链 = 自带 MinGW 的 Harbour 3.0.0(`D:\pearnly-tools\harbour-cdx-engine-*\hb30`):

```powershell
$hb = 'D:\pearnly-tools\harbour-cdx-engine-20260625-160424\hb30'
$env:PATH = "$hb\comp\mingw\bin;$hb\bin;$env:PATH"
$env:HB_INSTALL_PREFIX = $hb
Set-Location packaging\native
& "$hb\bin\hbmk2.exe" cdx_reindex_runner.prg -gtnul -static -comp=mingw '-ocdx_reindex_runner.exe'
```

产物为 32 位静态 exe(~1.2MB),作为独立子进程被调,位数与 64 位 companion.exe 无关。

## 用法

```
cdx_reindex_runner.exe <REINDEX|SEEK|SSEEK|TAGS> <账套目录> <表> [<标签> <KEY> <日志路径>]
cdx_reindex_runner.exe <APPLY|UNDO> <账套目录> <清单文件> <撤销日志> <等锁秒数> <日志路径>
```

可选参数可省略(NIL 防御);companion 走显式本地日志路径(不在共享账套留垃圾)。

- `SSEEK`:同 `SEEK`,共享只读打开(共享增量写之后回查用)。
- `APPLY` / `UNDO`:清单里还有 `X|表|行号`(打删除标记,撤销时原来没删的取消删除标记)。共享增量写(12-03 NLT,收款先用):共享打开表与 CDX、VFP 锁方案(与 Express 同位)、按清单追加 /
  比对后改 / 按增量加,索引随写随更;失败按撤销日志倒序撤回。清单与日志格式见 `cdx_reindex_runner.prg` 文件头与
  `companion/src/companion/shared_write.py`。写法来自 11-12 共享写入实验(`pearnly/shared-write-exp-f03e6a`,
  `docs/work/2026-11-12-shared-write-experiment.md`)。
- `ROWS`:共享只读,按清单里的「表 + 标签 + 键前缀」SEEK,回匹配行的行号(收款写前检查与读回按索引取行,`cdx_lookup.py`)。
  `cdx_reindex_runner.exe <ROWS> <账套目录> <清单文件> x x <输出路径>`。
- 当前随包 exe(12-24 热门存货):测试机2 用 Harbour 3.0.0 Rev. 16951(`C:\RecSetup\harbour\hb30`)编译,prg sha256 前缀 `26f3c408a5e3c3f1`,1,292,593 字节,exe sha256 前缀 `f12cdf10d64d5a2c`。`ROWS` 加一种查询 `F|编号|表|键表达式|键值|筛选条件`:只用筛选条件与它相同的标签(库存卡只含进货类行的那条),每个命中连整条键一起回(`hit|编号|行号|键`),调用方据此只读要的几行;老的 `K` 查询不变。69EXP\NLTTEST、69EXP\TEST、70EXP\test 上 330 件的行号与键逐件与整表读相同。
- 上一版(12-04 夜 A层接手6):测试机2 `C:\PearnlyStress\_a5rn` 用同一份 prg(sha256 前缀 `02179201def77517`)编译,1,292,081 字节,sha256 前缀 `153e637148d3121d`。打开表(OpenTable)在 `USE` 之前先「立即失败」探 CDX 锁(计入额度):Harbour 打开带结构化索引的表要先加一把不限时的共享读锁读索引头,别人长占 CDX 锁时以前会卡在 USE 里等到对方放锁(Procmon 实测 APPLY 50 秒、撤回 75 秒);现在等不到就当索引忙——APPLY 回 `conflict=index busy 表`,撤回记 `undo_failed=… index busy`。
- 上一版(12-04 晚 A层接手5,code review 修复第 6 / 7 / 8 条):测试机2 `C:\PearnlyStress\_a5rn` 用同一份 prg(sha256 前缀 `fd656af3148fdb2d`)编译,1,292,081 字节,sha256 前缀 `4a3e0100ca11331a`。`U` 支持多栏键(`U|表|行数|栏1=值;栏2=值`,首建 STLOC 品×仓 / GLBAL 科目×部门:取号后别人新追加的未删行每栏都相同才算撞上,报 `conflict=表:行号:栏1+栏2 taken`,不认空白行);撤回时关表与每一步改索引前先「立即失败」探表头 / 索引锁(用撤回额度),等不到就放弃该步、记 `undo_failed=… index busy`(整张表等不到记 `undo_stuck=表`),关表落盘挪到输出 `undone=` 之后;锁不到时撤回不再崩;等锁额度改为累计真正花在等锁上的时间(APPLY 一份、撤回一份)。
- 上一版(12-04 晚 A层接手5,撞号修复):测试机2 `C:\PearnlyStress\_a5rn` 用同一份 prg(sha256 前缀 `2ebeda8fae52e224`)编译,1,290,156 字节,sha256 前缀 `8a571ccdf568ef49`。新增 `U|表|取号时行数|字段=号`(本单号唯一):⓪预检与②最终持锁段核取号之后别人新追加的行(不含本批追加的),同号(含软删)或这一栏空白(别人正在存)就 conflict=,不写任何东西。
- 上一版:测试机2 用同一份 prg(sha256 前缀 `6492cac61dfd3373`)编译,1,283,639 字节,sha256 前缀 `ab315c0352e612ae`(12-04 夜两台实测:APPLY 分三段——⓪追加前先按②的锁法试锁并比对一遍(立刻放开;锁不到 / 对不上什么都不写、回 conflict=,不白用单号——实测 Express 卡在报错框时 CC 重试用掉 46 个号);①再追加本单新行(每行在 dbAppend 里锁表头→追加→放,不持任何已有行的锁;以前整批持行锁,跨网络一笔进货持锁 3.4 秒);②最后按「表名+行号」固定顺序逐行试锁本批所有要改的已有行(比对后改 / 增量 / 删除标记),不等待,任一行锁不到就全部放开、退避后整批重试,锁全后逐栏比对,全对上才写、写完即放(短临界区;锁不到 / 撞上撤回①的行、回 conflict= 由 CC 稍后重写),输出持行锁时长 held_us=(②临界区:第一把锁拿到 → 最后一把放开,微秒,QueryPerformanceCounter)、试锁失败重试次数 lock_retries=、①追加段 append_us=、半张单可见时长 half_us=(第一行新行写下 → ②写完放锁)、各追加表表头 / 索引锁占用 hdr=表:行数:追加最长us:追加合计us:提交最长us:提交合计us(表头锁只在每行 dbAppend 里,逐行锁放);撤回时某栏在我们写之后又被别人改过:数量、金额、余额只减回我们那一份,派生栏(清单里栏名带 ~,例 STMAS.UNITPR)与文字 / 日期栏留对方的值(undo_kept=)。此前 12-04 晚:比对后改 / 撤回时数字栏的值为空就按字节写空白;APPLY 加 X 打删除标记 / 撤销取消删除;ROWS 认 FOR .NOT.DELETED() 的标签)。 环境变量 PEARNLY_RUNNER_PAUSE_MS(①②之间停顿)/ PEARNLY_RUNNER_HOLD_MS(②锁全后持锁停顿,制造与 Express 的必然碰撞)只给两台实测用,产品不设。

## cc_remote_media.dll

CC 里看另一台电脑的画面时解 H.264 用(`src/companion/remote_control/viewer.py`,ADR-030),解码器是 Windows 自带的。
OpenUU v0.13.0 的 `apps/windows/native/openuu_win_media.cpp` 原样编进来,另加一个把画面按 NV12 取走的函数(`companion/remote-host/viewer_nv12.cpp`,D-208;
被控组件里那份没有它,两份内容不同),MIT,许可证 `companion/remote-host/THIRD-PARTY-LICENSE.txt` 随包带。
重编:`companion/remote-host/build.sh <源码> <放哪> viewer`,从 `<放哪>/viewer/` 拷来。

- 当前随包:1,051,648 字节,sha256 前缀 `7aeea5183e7cb998`。
