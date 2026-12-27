// 页面报错回传：与 Desk 同一份，打进本包、放在最前（LINE 编辑页直接开的是本包的 index.html，静态文件，挂不了站点那个带指纹的地址）。
import "../../apps/pearnly_core/pearnly_core/public/desk/errors.js";
import { createApp } from "vue";
import App from "./App.vue";
import { router } from "./router";
// 设计令牌必须**先**引入：app.css 里靠它覆盖（ADR-007：色值只有一份来源，
// 就是这份从旧产品整份搬来的设计系统）。
// 走打包器引入而不是 index.html 里挂 <link>：这样它会带 hash 参与构建，
// 不会被站点缓存成旧版本。
import "../design/pearnly-ui.css";
import "./styles/tailwind.css";
// app.css 放最后：我们的样式要能盖住 Tailwind 的工具类
// （例如给官方按钮指定主色，靠的就是"我们的类在后"）。
// Tailwind 自己带 base 层，所以 tailwind.css 必须排在 design 之后。
import "./styles/app.css";
// 手机键盘不盖住正在填的格：与 Desk、LINE 盘点页同一份共用脚本，打进本包（LINE 编辑页直接开的是本包的 index.html）。
import "../../apps/pearnly_core/pearnly_core/public/desk/keyboard.js";

const app = createApp(App).use(router);
// Vue 接住的组件报错不会再抛到 window：照常写控制台，并交给报错回传（public/desk/errors.js）记进 Error Log。
app.config.errorHandler = (error, _instance, info) => {
  console.error(error, info);
  (window as Window & { pearnlyReportError?: (error: unknown, kind: string) => void }).pearnlyReportError?.(error, "vue");
};
// 等**首个路由解析完**再挂载：`App.vue` 在 onMounted 里按路由判断"这是不是独立页"，
// 首路由还没解析时 `route.meta` 是空的，独立页会去调一次 `shell.describe`（403）。
// 那一声 403 不影响渲染，但会让人以为"没登录也能开这一页"是坏的。
router.isReady().then(() => app.mount("#app"));
