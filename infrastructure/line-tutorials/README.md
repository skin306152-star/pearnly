# LINE「使用手册」教程目录

ERP、Cowork、DMS 的 LINE 官方号「使用手册」读的目录（`pearnly_core.line_ui.tutorials`）：选功能 → 选视频 → 打开 YouTube。
这里是源文件，**不进镜像**：校验后上传到 R2 `pearnly-media/line-tutorials/<产品>.json`（公开地址
`https://media.pearnly.com/line-tutorials/<产品>.json`），服务端在有人点「使用手册」时读、缓存 10 分钟。加 / 换视频不用部署。

加一条视频：

1. 视频由用户本人传到 YouTube 频道（Pearnly，@pearnlyth），拿到公开地址。
2. 在这里对应主题填 `youtube`（`https://youtu.be/…` 或 `https://www.youtube.com/watch?v=…`）。没填地址的主题不显示，分类下一个都没有就不显示该分类。
3. `python3 scripts/publish-line-tutorials.py <产品>` 校验并列出用户能看到的标题；确认后加 `--upload` 上传。最多 10 分钟后 LINE 里生效。

`cell` 是分类，取产品菜单上的一项（标题、图标取那一项）：ERP purchase / sales / stocktake / collection；Cowork intake / stocktake / work
（Cowork 第 6 格现在锁着，有视频后要部署一次打开）；DMS portal / customer / booking（`pearnly_dms/menu/manual.py` 的 `CELLS`）。
主题标题四语都要写，官方、简短（界面文案规矩同术语表）。
