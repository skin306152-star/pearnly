# CC「切走要弹、静音只弹不响」（cc-away-notify，12-04 窗口 12）

来源：E12 真机（窗口5 接手 4，cc-attention-page-r 302e5d77c）——看着不弹通过；最小化 / 切到别的对话后回复完成不弹；最小化后记的提醒
40 秒没弹；静音没法比。评估与主会话审定：共享笔记「窗口12-评估-切走要弹-1204.md」（主会话 12-04：不推手机、页面自己的回复完成弹窗删掉）。
本分支叠在 `pearnly/cc-attention-page-r`（E12 页面那一半，先合）之上。

## 做了什么
- 服务端（共用层，ERP / Cowork 同一套）：转发线程一轮正常回完（空闲）时交 `attention.reply_done`——此刻没人看着那段对话（任一设备）
  才叫：实时推 `pearnly.reply_done` 给页面，并记在缓存（12 小时、最多 20 条）供桌面版心跳取。不写提醒表：不进对话卡片、不推手机。
  页面每次报「看得见」时记下这个人最后在用的设备（`attention.last_device`）。
- CC 桌面版心跳（ERP `cc_desktop.machine`、Cowork `companion.heartbeat` 两处，含只读文件夹成员的报到）带了 `away_after` 才回
  `away`（只给最后在用的那台：心跳带本机 CC 页面的设备编号 `attention_device`）与 `mute_sounds`；旧版不带，回复照旧。
- 页面：收到 `pearnly.reply_done` 就弹（任何对话，不再只盯当前这段），正看着那段不弹；浏览器页面在前台不弹。原来页面自己判回复完成的
  那段删掉。页面经桥报 `attention_seen` 时带上设备编号。
- 桌面版：`away.py` 管心跳带的两项与收回的条目；托盘 `_on_away` 按 `reply:<编号>` 只弹一次（页面弹过、心跳又带来都算一次），
  人正看着那段不弹，一批合成最新一条；账户静音时应用通知带 `ToastAudio(silent=True)`（托盘气泡本来无声）。版本号随主会话统一发版（1.12.27）改，本分支不动。

## 已知限制
- 最小化后靠心跳带回，最长约 60 秒才弹（心跳每分钟一次）。没有改动小的更快通道（页面暂停后不跑；文件夹同步 ERP 没有），
  按主会话 12-04 接受 60 秒。
- 多台电脑登录同一用户：只给最后报过「看得见」的那台带；还没记过时都给（宁可多弹不漏）。
- 提醒（notices）在桌面版页面暂停时仍只经文件夹同步带（Cowork 任务提醒）；对话提醒走心跳不在本批。

## 验证
- 单测：`tests/test_cc_attention.py`（ReplyDoneTests）、`tests/test_assistant.py`（转发线程只在空闲时交）、`tests/test_assistant_ui.py`、
  `companion/tests/test_away.py`、`companion/tests/test_mrerp_member_channel.py`。
- 真机（交 local_32922aae，CC 测试包用本分支构建（版本号仍显示 1.12.26））：最小化后回复完成 ≤ 约 1 分钟托盘弹、点开到那段对话；切到别的对话完成页面弹；
  账户静音只弹不响；两台电脑同一账号只最后在用的那台弹；看着那段不弹。
