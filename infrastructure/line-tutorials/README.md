# LINE「使用手册」教程目录

ERP、Cowork 的 LINE 官方号第 6 格「使用手册」读的目录（`pearnly_core.line_ui.tutorials`）。这里是源文件，**不进镜像**：
校验后上传到 R2 `pearnly-media/line-tutorials/<产品>.json`（公开地址 `https://media.pearnly.com/line-tutorials/<产品>.json`），
服务端在有人点「使用手册」时读、缓存 10 分钟。加 / 换视频不用部署。

加一条视频：

1. 视频转 mp4（H.264 + AAC，≤200MB）、封面 JPEG（≤1MB），文件名带版本（如 `erp/tutorial/collection-cc-v1.mp4`），用 wrangler 传到 `pearnly-media`。
   上传前不要访问新地址（Cloudflare 会把 404 缓存 4 小时）。
2. 在这里对应主题填 `video` / `preview`（完整 https 地址），有 YouTube 就填 `youtube`。没填地址的主题不显示，分类下一个可播的都没有就不显示该分类。
3. `python3 scripts/publish-line-tutorials.py erp` 校验并列出用户能看到的标题；确认后加 `--upload` 上传。最多 10 分钟后 LINE 里生效。

`cell` 是产品富菜单的功能格（ERP：purchase / sales / stocktake / collection；Cowork：intake / stocktake / work），分类的标题、图标取那一格。
主题标题四语都要写，官方、简短（界面文案规矩同术语表）。
