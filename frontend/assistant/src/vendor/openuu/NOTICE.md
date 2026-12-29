# OpenUU 网页端的连接、解码、键盘映射

- 来源：<https://github.com/onekb/OpenUU>，标记 v0.13.0（`fa94bb86709c`），MIT，见同目录 [LICENSE](LICENSE)。
- 取了：`deploy/cloudflare-worker/public/web/` 的 `transport.js`、`media.js`、`keymap.js`、`stun.js`；`pkg/` 由 `crates/openuu-web` 自己编译（Rust → WebAssembly，wasm-bindgen 0.2.130），不用上游现成的文件。
- 没取：上游的页面、样式、文件管理与终端界面。界面在 `components/remote/`，用 CC 自己的组件。
- 我们的改动（文件里标 `Pearnly:`）：
  - 不连上游作者的任何服务器：去掉默认中转、寻址服务与公共兜底，中转只用站点给的；
  - 每次连接用一次性身份，不存在浏览器里；
  - 没有硬件解码的手机改用软件解码（上游只肯用硬件，一帧都出不来）；
  - 文件一段一段发（原来整个读进内存再发），断了从上一段接着；
  - 走着中转时隔一会儿再试直连（原来只试一次）；
  - 能问此刻是不是真走直连（`directOpen`）：文件的小段只在直连上送，不漏到中转；
  - 能指定经中转发一条（`sendRelay`），直连上的 ping 有回音时说一声（`onDirectPong`）：换路时按键、鼠标不乱（`lib/remote-road.ts`）；
  - STUN 只留 Cloudflare 与 Google 两个公共地址。
- 升级：换新标记时重放上面几处改动，跑 `tests/test_remote_vendor.py`。
