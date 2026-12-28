// 桌面端（companion/ 里的 Tomo 窗口）和网页一起用的三件事，浏览器里打开时也照常生效：
//
//   window.tomo.ask(text) — 桌面端快捷键呼出的输入条把文字交给这里：开一个新对话发出去（空文字只开新对话）；
//                           Ctrl+N、托盘「新对话」、快捷提问都走这里，新对话一律开在「最近」
//   回复完成通知          — 窗口不在前台时回复完成，弹系统通知（桌面端已授权；浏览器只在用户授权过时弹，经后台脚本弹，
//                           见 lib/notify.ts），点了打开这段对话
//   整窗拖文件            — 文件拖到对话页任何地方都加进输入框，不会被浏览器当成网页打开
//   window.tomo.settings  — 桌面端托盘「连接与设置」/ Ctrl+, 打开设置
//   window.tomo.open(id)  — 桌面端托盘通知点开：打开那段对话（空串 = 定时任务页；「/assistant?company=…」等页内深链接打开
//                           那家公司的主档页 / 待处理，CC 桌面版 1.9.1 起），由 lib/nav.ts 的深链接接手
//   window.tomo.busy()    — 桌面端关窗口时问一句：正在回复就等回复完（通知弹出）再退出窗口进程（companion/window_main.py）
//   提醒通知              — 本站提醒（定时任务提醒、完成简报）：桌面端窗口里弹系统通知（同一条与托盘按 notice:编号 去重）；
//                           浏览器里开了推送就由后台脚本弹，没开才在页面不在前台时弹

import { useAui } from "@assistant-ui/react";
import { useEffect, useRef, useState } from "react";
import { lang } from "@/i18n";
import { isViewing, onNotice, onReplyDone, reportingDevice } from "@/lib/managed-agents/activity";
import { setDraft, useProjects } from "@/lib/managed-agents/projects";
import { deepLink, showNote } from "@/lib/notify";
import { APP_NAME, loadProfile, useProfile } from "@/lib/profile";
import { reportCaught, withReport } from "./caught";

type Message = { role?: string; content?: unknown };

declare global {
  interface Window {
    tomo?: {
      ask: (text: string) => void;
      settings: (section?: string) => void;
      open: (target: string) => void;
      busy: () => boolean;
    };
  }
}

/** 打开设置（section：general / connections / system）；设置窗口在 components/settings.tsx 里听这个事件。 */
export function openSettings(section = "") {
  window.dispatchEvent(new CustomEvent("tomo-settings", { detail: section }));
}

/** 设置里有没有「连接」一栏（同 components/settings.tsx：CC 桌面版都有「此电脑 → 连接」；浏览器里产品声明了电脑列表
 *  `connect.computers` 才有只读的「连接」——按声明，不按产品名写死，欠账 B50）。选公司弹窗一家都没有时的「连接」按钮跟着它，
 *  没有这一栏的地方不出按钮。 */
export function useHasConnections(): boolean {
  const [app, setApp] = useState(false);
  const declared = useProjects((s) => !!s.connect.computers);
  useEffect(() => {
    let alive = true;
    void desktop().then((found) => alive && setApp(!!found));
    return () => {
      alive = false;
    };
  }, []);
  return app || declared;
}

/** 账户静音（User.mute_sounds）：系统通知照弹、不出声（C-7）；取不到当没静音。 */
const muted = () => loadProfile().then((profile) => !!profile?.mute_sounds, () => false);

/** 打开某段对话（target 是对话编号，空串 = 定时任务页，「/assistant?…」是深链接）；lib/nav.ts 的 useDeepLinks 听这个事件。 */
export function openTarget(target: string) {
  window.dispatchEvent(new CustomEvent("tomo-open", { detail: String(target ?? "") }));
}

function lastReply(messages: readonly Message[]): string {
  const last = [...messages].reverse().find((m) => m.role === "assistant");
  const parts = Array.isArray(last?.content) ? (last.content as Array<{ type?: string; text?: string }>) : [];
  const text = parts.filter((p) => p.type === "text").map((p) => p.text ?? "").join(" ");
  const flat = text.replace(/[#*_`>|-]+/g, " ").replace(/\s+/g, " ").trim();
  return flat.length > 120 ? `${flat.slice(0, 119)}…` : flat;
}

/** pushOn：这台浏览器开着推送通知（lib/push.ts），提醒交给后台脚本弹；sessionId：当前对话（回复完成通知点开它）。 */
export function useDesktopBridge(
  isRunning: boolean,
  messages: readonly Message[],
  title: string,
  pushOn = false,
  sessionId: string | null = null,
) {
  const aui = useAui();
  const pushOnRef = useRef(pushOn);
  useEffect(() => {
    pushOnRef.current = pushOn;
  }, [pushOn]);
  const runningRef = useRef(isRunning);
  useEffect(() => {
    runningRef.current = isRunning;
  }, [isRunning]);

  useEffect(() => {
    window.tomo = {
      ask(text: string) {
        const value = String(text ?? "").trim();
        setDraft({});
        aui.threads().switchToNewThread();
        if (!value) return;   // 只开新对话（桌面端菜单「新对话」）
        // 新对话切过去后下一帧才是当前对话，再把文字放进输入框发出
        requestAnimationFrame(() =>
          requestAnimationFrame(() => {
            const composer = aui.thread().composer();
            composer.setText(value);
            composer.send();
          }),
        );
      },
      settings: (section?: string) => openSettings(section ?? ""),
      open: (target: string) => openTarget(target),
      busy: () => runningRef.current,
    };
    return () => {
      delete window.tomo;
    };
  }, [aui]);

  // 回复完成：服务端在一轮结束时判有没有人看着那段对话（任一设备），没人看才推来（attention.reply_done，12-04 E12）。
  // 不再只盯当前对话：切到别的对话、标签页藏起来都照弹；本页正看着那段（刚切回来）不弹。
  // CC 桌面版：经桥交托盘弹（reply_done，同心跳带回的那条按 reply:编号 去重）——窗口最小化时页面被暂停，网页通知弹不出、
  // 原来只能等下一次心跳（12-04 真机 23–67 秒）；旧版桌面端不认这个方法时照旧弹网页通知。
  useEffect(
    () =>
      onReplyDone((session, done) => {
        if (session && isViewing(session)) return;
        // 多台电脑 / 多个标签页：只在完成那一刻这个人最后在用的那页弹（服务端带 device；没记过在用哪台为空，都弹）
        if (done.device && done.device !== reportingDevice()) return;
        const show = (silent: boolean) =>
          showNote(done.title || APP_NAME, done.text, done.id, session ? deepLink(session) : "/assistant", undefined, silent);
        if (isDesktopApp()) {
          void muted().then((silent) =>
            desktop()
              .then((api) => api?.call("reply_done", { reply: done.id, session, title: done.title, text: done.text, silent }))
              .then((result) => (result?.ok ? undefined : show(silent)))
              .catch(withReport(() => show(silent), "desktop")));
          return;
        }
        // 浏览器：页面在前台不弹（侧栏有圆点）；回复完成不推手机 / 浏览器推送，所以开没开推送都由这里弹
        if (document.hasFocus()) return;
        void muted().then(show);
      }),
    [],
  );

  useEffect(
    () =>
      onNotice((notice) => {
        // 正看着这条提醒挂的那段对话：不弹不响（C-3，用户 11-14：在当前对话框的时候无提示音和通知）。
        // 桌面端：其余照弹（托盘同一条按 tag 只弹一次）；浏览器：开了推送由后台脚本弹，没开且页面不在前台才弹
        if (notice.session && isViewing(notice.session)) return;
        const desktopApp = isDesktopApp();
        if (!desktopApp && (pushOnRef.current || document.hasFocus())) return;
        const link = deepLink(notice.session || "", notice.view || "");
        void muted().then((silent) =>
          showNote(notice.title || APP_NAME, notice.text, `notice:${notice.id}`, link, () => openTarget(notice.session || link), silent));
      }),
    [],
  );

  useEffect(() => {
    // 拖着文件进窗口时整窗出提示（同 claude.ai，样式 .cc-dropzone）；进出子元素会成对触发 enter / leave，按计数判断真正离开
    let depth = 0;
    const root = document.documentElement;
    const show = (on: boolean) => (on ? root.setAttribute("data-cc-dropping", "") : root.removeAttribute("data-cc-dropping"));
    const enter = (e: DragEvent) => {
      if (!e.dataTransfer?.types.includes("Files")) return;
      depth += 1;
      show(true);
    };
    const leave = (e: DragEvent) => {
      if (!e.dataTransfer?.types.includes("Files")) return;
      depth = Math.max(0, depth - 1);
      if (!depth) show(false);
    };
    const over = (e: DragEvent) => {
      if (e.dataTransfer?.types.includes("Files")) e.preventDefault();
    };
    const drop = (e: DragEvent) => {
      depth = 0;
      show(false);
      if (!e.dataTransfer?.files.length) return;
      // 拖到输入框上的已由输入框自己收下（它会标记 defaultPrevented），这里只收其他地方的
      const handled = e.defaultPrevented;
      e.preventDefault();
      if (handled) return;
      for (const file of Array.from(e.dataTransfer.files)) void aui.thread().composer().addAttachment(file);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      show(false);
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  }, [aui]);
}

// ---------------------------------------------------------------------------
// 桌面端的本机设置（设置里「此电脑」一栏）：Tomo 窗口经 QWebChannel 放进 window.tomoDesktop
// （companion/src/companion/tomo_bridge.py）；浏览器里没有，这一栏就不显示。

export type MemberStatus = "online" | "processing" | "attention" | "offline" | "connecting" | "paused";
/** device_state（CC 桌面版 1.7.0，ADR-021）：服务端说这个成员的密钥不再用——superseded（这台电脑在这条连接上已有自己的
 *  密钥）、claimed_elsewhere（同一配对码抄到了另一台电脑）；这个成员停着，等对话页重新登记。旧版没有这一项。 */
export type DesktopMember = {
  id: string; name: string; kind: string; paused: boolean; status: MemberStatus; folders: string[] | null; device_state?: string;
  // 这个成员连的站点与通道（CC 桌面版 1.11.0，features 含 sites，ADR-025）：cowork = Cowork 站点；core = 共用机器通道（ERP 站点）
  site?: string; channel?: string;
};
/** 位置给谁读：channels 里是成员的通道（cowork / core，同 DesktopMember.channel）。 */
// defaults：位置默认给哪几种成员读（1.12.18 起；只有这几种的最后一个位置勾不掉）
export type PlaceChannels = { show: boolean; members: string[]; defaults?: string[]; places: { path: string; channels: string[] }[] };
export type DesktopState = {
  version: string;
  site: string; // 这台电脑连的公司（站点域名），没连是空
  express_roots: string[];
  // 这台电脑的「Express 位置」（CC 桌面版 1.12.0，features 含 express_places，用户 10-24）：只读这些盘 / 文件夹下的 Express，
  // Cowork 与 ERP 共用；设置里添加（add_place，原生选择框）/ 移除（remove_place）
  express_places?: string[];
  // 每个位置给哪几种成员读（CC 桌面版 1.12.17，features 含 place_channels，11-07 共用电脑隔离）：show = 位置后面要不要摆
  // 「Cowork / ERP」勾（同时有两种 Express 成员，或有哪种成员缺了某个位置）；改一个位置用桥的 place_channels（path, channels）
  place_channels?: PlaceChannels;
  // 每个位置下面有哪些年度文件夹（CC 桌面版 1.12.19，11-08）：新的在前；设置页在位置下面一行列出。旧版桌面端没有这一项
  place_years?: { path: string; years: string[] }[];
  // 账套所在的服务器这会儿连不上（D-107）：电脑照样连得上，设置页写在「已连接」后面。旧版桌面端没有这一项
  express_offline?: boolean;
  members: DesktopMember[];
  autostart: boolean;
  keep_awake?: boolean; // CC 开着时保持电脑唤醒（companion keep_awake.py，1.7.0）；旧版桌面端没有这一项
  keep_awake_on_battery?: boolean; // 用电池时也保持（10-18 起默认关）
  hotkey: boolean;
  update: { state: string; version: string };
  features?: string[]; // "company_folders"：文件夹随公司选（pick_folder）；1.6.0 以前的桌面端没有；"devices"：多台电脑（1.7.0）
  legacy_roots?: LegacyRoot[];
  device?: { key?: string; name?: string }; // 这台电脑的设备密钥与电脑名（1.7.0，features 含 devices），对话页登记时带上
  cloud_link?: boolean; // 这台电脑存了云端 Express 连接（cloud_link/link_store.py）：对话页代云端那台电脑登记；没有就不出现
};
/** 以前在设置里授权、现在没有公司和任务在用的根目录（设置里「以前授权的文件夹」一行清理用）。 */
export type LegacyRoot = { member: string; id: string; path: string };
export type DesktopResult = { ok: boolean; message?: string; cancelled?: boolean; roots?: string[]; other_site?: string; code?: string; id?: string };

type Signal<A extends unknown[]> = { connect(cb: (...args: A) => void): void; disconnect(cb: (...args: A) => void): void };
type Channel = {
  state(cb: (json: string) => void): void;
  call(method: string, args: string, cb: (json: string) => void): void;
  changed: Signal<[]>;
  done: Signal<[string, string]>;
};

declare global {
  interface Window {
    qt?: { webChannelTransport?: unknown };
    tomoDesktop?: Channel;
  }
}

export type Desktop = {
  state(): Promise<DesktopState>;
  call(method: string, args?: Record<string, unknown>): Promise<DesktopResult>;
  onChanged(cb: () => void): () => void;
};

function wrap(channel: Channel): Desktop {
  // 慢的操作（配对、换 Express 文件夹、找 Express）：先回 job，做完发 done。done 可能比 job 编号先到（很快做完时），
  // 所以一直听着：先到的结果先存起来，拿到编号再取（2026-10-10 测试机选本地小文件夹后一直「正在查找…」）。
  const early = new Map<string, string>();
  const waiting = new Map<string, (result: string) => void>();
  channel.done.connect((job, result) => {
    const deliver = waiting.get(job);
    if (!deliver) return void early.set(job, result);
    waiting.delete(job);
    deliver(result);
  });
  return {
    state: () => new Promise((resolve) => channel.state((json) => resolve(JSON.parse(json)))),
    call: (method, args = {}) =>
      new Promise((resolve) => {
        channel.call(method, JSON.stringify({ ...args, lang }), (json) => {
          const first = JSON.parse(json) as DesktopResult & { job?: string };
          if (!first.job) return resolve(first);
          const result = early.get(first.job);
          if (result !== undefined) {
            early.delete(first.job);
            return resolve(JSON.parse(result));
          }
          waiting.set(first.job, (text) => resolve(JSON.parse(text)));
        });
      }),
    onChanged(cb) {
      channel.changed.connect(cb);
      return () => channel.changed.disconnect(cb);
    },
  };
}

let pending: Promise<Desktop | null> | null = null;

/** 在 Tomo 桌面端里返回本机设置的接口；浏览器里返回 null。 */
export function desktop(): Promise<Desktop | null> {
  if (!window.qt?.webChannelTransport) return Promise.resolve(null);
  pending ??= new Promise((resolve) => {
    if (window.tomoDesktop) return resolve(wrap(window.tomoDesktop));
    const ready = () => window.tomoDesktop && resolve(wrap(window.tomoDesktop));
    window.addEventListener("tomo-desktop", ready, { once: true });
    setTimeout(() => resolve(window.tomoDesktop ? wrap(window.tomoDesktop) : null), 5000);
  });
  return pending;
}

// ---------------------------------------------------------------------------
// 公司的文件夹（ADR-020）：只在 CC 桌面版里经 Windows 原生选择框选，页面不传任何路径（桥也不收）。选好的 binding
// 原样交给服务端（lib/companies.ts 的 bindFolder → companies.api.folder_bind）。1.6.0 以前的桌面端没有 company_folders，
// 页面提示更新。

export const COMPANY_FOLDERS = "company_folders";
/** 多台电脑（ADR-021，CC 桌面版 1.7.0）：state().device 有设备密钥、成员带 device_state、remove 先吊销本机这把密钥（回 job）。 */
export const DEVICES = "devices";
/** 每个成员带自己的站点与通道（CC 桌面版 1.11.0，ADR-025）：同一台电脑可以同时连一个 Cowork 站点和一个 ERP 站点。 */
export const SITES = "sites";
/** 「Express 位置」清单（CC 桌面版 1.12.0，桥的 add_place / remove_place）：可以添加多个盘 / 文件夹，只读它们下面的 Express。 */
export const EXPRESS_PLACES = "express_places";
/** 每个「Express 位置」给哪几种成员读（CC 桌面版 1.12.17，11-07 共用电脑隔离）：state().place_channels + 桥的 place_channels。 */
export const PLACE_CHANNELS = "place_channels";
/** 代录 Express（10-26，入口与直写分开）：桥的 operator_state / operator_control / operator_frame / operator_authorize /
 *  operator_forget（companion tomo_bridge.py）。没有这一项的桌面版（和网页、手机）上，代录只发起、不在本页看进度。 */
export const OPERATOR = "operator";
/** MR.ERP 登录在 CC 里授权（ADR-026 第 7 条，11-02）：桥的 mrerp_authorize 收站点发的一次性票，弹原生小窗收用户名和密码，
 *  经机器通道交给站点、站点收下了再存本机；页面拿不到密码。没有这一项的桌面版提示更新。 */
export const MRERP_LOGIN = "mrerp_login";
/** mrerp_authorize 另收「连接 MR.ERP」弹窗里输的用户名、密码（11-23 用户「第一个弹窗不行吗」），不再弹原生小窗；没有这一项的
 *  桌面版提示更新。 */
export const MRERP_LOGIN_INLINE = "mrerp_login_inline";
/** 共用连接弹窗收密码（云端 Express 第二阶段 D5）：cloud_connect / cloud_operator_authorize 带 inline: true 时收弹窗里填的密码，
 *  cloud_connect 不带密码就用本机存的（没存回 password_required）；cloud_status 带 remembered / reason / places / cloud；
 *  cloud_rescan / cloud_add_place。没有这一项的桌面版照旧弹原生小窗。 */
export const CONNECT_DIALOG = "connect_dialog";
/** 远程控制的被控端（ADR-030）：桥的 remote_state / remote_enable / remote_disable / remote_disconnect。没有这一项的桌面版不出入口。 */
export const REMOTE_CONTROL = "remote_control";
/** 在 CC 桌面版里看另一台电脑的画面（lib/remote-view.ts）。 */
const REMOTE_VIEW = "remote_view";

/** 这个产品的站点在桌面端里是哪种通道：ERP 走共用机器通道（core），其余是 Cowork。 */
export function channelOf(product: string | undefined): string {
  return product === "erp" ? "core" : "cowork";
}

/** 这台电脑连着的各个站点（CC 桌面版 1.11.0 起成员带 site）：同一台电脑可以同时连一个 Cowork 站点和一个 ERP 站点，
 *  CC 窗口里直接在它们之间切换（用户菜单，用户 10-25「不用先退出再登录；重新打开回到上次那个站点」——窗口记着上次的对话页）。 */
export function connectedSites(state: Pick<DesktopState, "members"> | null | undefined): string[] {
  const sites = (state?.members ?? []).map((m) => m.site ?? "").filter((site) => !!site);
  return [...new Set(sites)].sort();
}

export function useConnectedSites(): string[] {
  const [sites, setSites] = useState<string[]>([]);
  useEffect(() => {
    let alive = true;
    let off = () => {};
    void desktop().then(async (api) => {
      if (!api || !alive) return;
      const load = () => void api.state().then((state) => alive && setSites(connectedSites(state)));
      load();
      off = api.onChanged(load);
    });
    return () => {
      alive = false;
      off();
    };
  }, []);
  return sites;
}

/** 这台电脑在本产品通道上连着的别的站点（`otherSite`，本机状态一变就重算）：对话页欢迎处的「此电脑连接的是 …」用。不在桌面端里、
 *  不是 Cowork / ERP 页面时 site 是空串。 */
export function useOtherSite(product: string | undefined): { api: Desktop | null; site: string } {
  const [value, setValue] = useState<{ api: Desktop | null; site: string }>({ api: null, site: "" });
  useEffect(() => {
    if (product !== "cowork" && product !== "erp") return;
    let alive = true;
    let off = () => {};
    void desktop().then((api) => {
      if (!api || !alive) return;
      const load = () =>
        void api.state().then((state) => alive && setValue({ api, site: state && "members" in state ? otherSite(state, product) : "" }));
      load();
      off = api.onChanged(load);
    });
    return () => {
      alive = false;
      off();
    };
  }, [product]);
  return value;
}

/** 切到这台电脑连着的另一个站点的对话页（那边登录过就直接进，会话各站点各自保存在窗口里）。 */
// map: switch-account
export function openSite(site: string) {
  if (site && site !== location.host) location.assign(`https://${site}/assistant`);
}

/** 连着本站的成员。旧桌面端（成员不带 site）所有成员同一个站点：站点就是本站才算。 */
export function membersHere(state: Pick<DesktopState, "members" | "site">): DesktopMember[] {
  if (!state.members.some((m) => m.site)) return !state.site || state.site === location.host ? state.members : [];
  return state.members.filter((m) => m.site === location.host);
}

/** 这台电脑在本产品的通道上连着别的站点（要「改连」）：回那个站点；没有回空串。 */
export function otherSite(state: Pick<DesktopState, "members" | "site">, product: string | undefined): string {
  if (membersHere(state).length) return "";
  if (!state.members.some((m) => m.site)) return state.site && state.site !== location.host ? state.site : "";
  const kind = channelOf(product);
  return state.members.find((m) => (m.channel || "cowork") === kind && m.site && m.site !== location.host)?.site ?? "";
}

/** 这台电脑在本产品通道上连着的别的站点已经用不了（12-14 线上：测试留下的 testcowork 连接，员工登录正式站点后只看到「改连」）：
 *  那边的成员每一个都是服务端说过密钥永久不再用——superseded / claimed_elsewhere（PERMANENT_DEVICE_STATES）。
 *  rejected 不算：CC 桌面版 1.12.1 起会低频再探、服务端又认就自己恢复（companion device_link.Rejections，12-15），
 *  自动改走会把可能自愈的电脑从它的站点拉走（主会话 12-15 定）。只是连不上（offline）也不算：那边可能只是在部署、断网。
 *  这两种由对话页欢迎处的提示条让人点「改连」选一次。暂停的不算。不按站点名认测试站。 */
export function staleElsewhere(state: Pick<DesktopState, "members" | "site">, product: string | undefined): boolean {
  if (!otherSite(state, product)) return false;
  const kind = channelOf(product);
  const there = state.members.some((m) => m.site)
    ? state.members.filter((m) => (m.channel || "cowork") === kind && m.site && m.site !== location.host)
    : state.members;
  return there.length > 0 && there.every((m) => !m.paused && PERMANENT_DEVICE_STATES.includes(m.device_state ?? ""));
}

// 服务端说过就不会再变回来的 device_state（companion device_link：SUPERSEDED / CLAIMED_ELSEWHERE；STALE_KEY=rejected 会自愈，不在内）
export const PERMANENT_DEVICE_STATES: readonly string[] = ["superseded", "claimed_elsewhere"];

// 看到那边用不了时隔一会儿再看一次才改连：那边刚被重新登记、密钥马上换好的，不至于被拉走
export const STALE_RECHECK_MS = 20_000;

/** 桥给的绑定（reader / root_id / folder / label / share / device），页面不读也不改，原样转交。 */
export type FolderBinding = { reader: string; root_id: string; folder: string; label: string; share: string; device: string };
export type PickCode = "not_connected" | "other_site" | "program_folder" | "too_broad" | "contains_existing" | "roots_full";
export type PickResult =
  | { ok: true; binding: FolderBinding; name: string; created: boolean; reported: boolean }
  | { ok: false; cancelled: true }
  | { ok: false; cancelled?: false; code: PickCode; message: string };

/** 弹原生选择框选一个公司文件夹；浏览器里回 null。 */
export async function pickFolder(): Promise<PickResult | null> {
  const api = await desktop();
  if (!api) return null;
  return (await api.call("pick_folder")) as unknown as PickResult;
}

/** MR.ERP 登录授权的结果：成功、取消，或失败码（站点的 ticket_invalid / denied / login_invalid / unsupported，
 *  桥的 not_connected，本机的 network / unauthorized / store_failed）。 */
export type MrErpLoginResult =
  | { ok: true; written: boolean; authorized: { username?: string; device?: string; at?: string } }
  | { ok: false; cancelled: true }
  | { ok: false; cancelled?: false; code: string };

/** 这台电脑的设备密钥（站点发票时认电脑用，同登记电脑带的那一个）；浏览器、旧桌面版回空串。 */
export async function deviceKey(): Promise<string> {
  const api = await desktop();
  if (!api) return "";
  const state = await api.state().catch(withReport(() => null, "desktop"));
  return String(state?.device?.key ?? "");
}

/** 把站点发的一次性票与「连接 MR.ERP」弹窗里输的用户名、密码交给本机桥（11-23）：桥经机器通道交给站点、再存本机凭据管理器。
 *  密码只走这一条（本机桥），不经网络请求、不存、不进错误上报；调用方交完即清空。管理员的站点也写，使用成员只存本机（written）。
 *  浏览器里回 null（没有桥，交不出去）。 */
export async function authorizeMrErp(ticket: string, username: string, password: string): Promise<MrErpLoginResult | null> {
  const api = await desktop();
  if (!api) return null;
  const result = (await api.call("mrerp_authorize", { ticket, username, password })) as unknown as Record<string, unknown>;
  // written：站点也收下了（管理员）；false = 使用成员，只存了这台电脑（主会话 11-02 定）
  if (result.ok === true) return { ok: true, written: result.written === true, authorized: (result.authorized as Record<string, string>) ?? {} };
  if (result.cancelled === true) return { ok: false, cancelled: true };
  return { ok: false, code: String(result.code ?? "failed") };
}

/** 在不在 CC 桌面版里；这个桌面版能不能随公司选文件夹（state().features）；这台电脑的电脑名（1.7.0，同绑定里带的 device，
 *  主档页认「本机这一行」：同一条连接上几台电脑各有一行时，连接相同还要电脑名相同）。 */
export type DesktopFeatures = {
  app: boolean; companyFolders: boolean; deviceName?: string; operator?: boolean; mrerpLogin?: boolean; mrerpLoginInline?: boolean;
  connectDialog?: boolean; remote?: boolean; remoteView?: boolean;
};

let features: DesktopFeatures | null = null;
let readingFeatures: Promise<DesktopFeatures> | null = null;

/** 读一次桥的 state().features（浏览器里直接回不在桌面版；读不到当旧桌面版）。读过就记住。 */
export function loadDesktopFeatures(): Promise<DesktopFeatures> {
  if (features) return Promise.resolve(features);
  if (!isDesktopApp()) return Promise.resolve((features = { app: false, companyFolders: false }));
  readingFeatures ??= desktop()
    .then((api) => api?.state())
    .then((state) => ({
      app: true,
      companyFolders: !!state?.features?.includes(COMPANY_FOLDERS),
      ...(state?.features?.includes(OPERATOR) ? { operator: true } : {}),
      ...(state?.features?.includes(MRERP_LOGIN) ? { mrerpLogin: true } : {}),
      ...(state?.features?.includes(MRERP_LOGIN_INLINE) ? { mrerpLoginInline: true } : {}),
      ...(state?.features?.includes(CONNECT_DIALOG) ? { connectDialog: true } : {}),
      ...(state?.features?.includes(REMOTE_CONTROL) ? { remote: true } : {}),
      ...(state?.features?.includes(REMOTE_VIEW) ? { remoteView: true } : {}),
      ...(state?.features?.includes(DEVICES) ? { deviceName: String(state.device?.name ?? "") } : {}),
    }))
    .catch(withReport(() => ({ app: true, companyFolders: false }), "desktop"))
    .then((value) => (features = value));
  return readingFeatures;
}

// 本机读文件夹用的连接（桥给的 binding.reader）：选过一次就记在这台电脑上，主档页据此认出「本机这一行」
// （服务端 detail 给了 mine 就以它为准）。只是界面上认行，权限仍由服务端按连接判。
const READERS_KEY = "cc.desktop.readers";

export function knownReaders(): string[] {
  try {
    const value = JSON.parse(localStorage.getItem(READERS_KEY) || "[]") as unknown;
    return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
  } catch {
    return [];
  }
}

export function rememberReader(reader: string) {
  if (!reader || knownReaders().includes(reader)) return;
  try {
    localStorage.setItem(READERS_KEY, JSON.stringify([...knownReaders(), reader].slice(-10)));
  } catch {
    // 存不了：这次照样能用，下次靠服务端的 mine
  }
}

export function useDesktopFeatures(): DesktopFeatures {
  const [value, setValue] = useState<DesktopFeatures>(features ?? { app: isDesktopApp(), companyFolders: false });
  useEffect(() => {
    let alive = true;
    void loadDesktopFeatures().then((found) => alive && setValue(found));
    return () => {
      alive = false;
    };
  }, []);
  return value;
}

// ---------------------------------------------------------------------------
// 用登录的账号连上这台电脑（2026-10-10 起取代手抄配对码）：桌面端打开对话页时自动做一次，
// 本站按账号权限发一把只交给本机的密钥（pearnly_cowork.companion.api.register），桌面端拿它静默配对。
// 只在 Cowork 站点上做；已连着这家公司不重复做；已连着别家、或这条连接正被另一台电脑用着，
// 都不自动抢，等用户在设置里点。

export type Link =
  | { kind: "idle" }
  | { kind: "connecting" }
  | { kind: "in_use"; generation: number }
  | { kind: "other_site"; site: string }
  | { kind: "not_admin" }
  | { kind: "no_connection" }
  | { kind: "update_needed" }
  | { kind: "removed" }
  | { kind: "failed"; message: string };

let link: Link = { kind: "idle" };
const listeners = new Set<(value: Link) => void>();

function setLink(value: Link) {
  link = value;
  for (const cb of listeners) cb(value);
}

export function currentLink(): Link {
  return link;
}

export function onLink(cb: (value: Link) => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

type Registered =
  | { status: "created"; token: string }
  | { status: "in_use"; generation: number }
  | { status: "no_connection" }
  | { status: "update_needed" | "exists" | "removed"; token?: undefined };

/** 这台电脑（CC 桌面版 1.7.0 起，state().features 含 devices）：设备密钥与电脑名；旧版、取不到是 null（走一条连接一个槽位的旧路）。 */
export type ThisComputer = { key: string; name: string } | null;

export function thisComputer(state: Pick<DesktopState, "features" | "device"> | null | undefined): ThisComputer {
  const key = String(state?.device?.key ?? "");
  return state?.features?.includes(DEVICES) && key ? { key, name: String(state.device?.name ?? "") } : null;
}

type RegisterOptions = { replace?: number; device?: ThisComputer; rekey?: boolean; rejoin?: boolean };

async function register(express: boolean, { replace, device, rekey, rejoin }: RegisterOptions = {}): Promise<Registered | Link> {
  // register v2（ADR-021）：带设备密钥时每台电脑在池里各有自己的密钥、彼此不顶替（replace 只属于旧路）；rekey = 这台电脑
  // 已有密钥、本机却没有能用的成员（重装过、被服务端说不再用），换一把新的。每次都用新的请求号：同一个请求号重放 rekey
  // 只回 exists、不带新密钥（第 1 批审查小 4）。rejoin = 这台电脑被「电脑」列表移除过，人在设置里亲手点了「连接」：
  // 只有这时服务端才让它作为新电脑回来，打开页面的自动登记只回 removed（第 6 批审查第 2 条）。设备密钥只进请求体，不进地址栏。
  const res = await fetch("/api/method/pearnly_cowork.companion.api.register", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": window.csrf_token ?? "" },
    body: JSON.stringify({
      request_key: crypto.randomUUID(),
      express,
      ...(device
        ? { device_key: device.key, device_name: device.name, ...(rekey ? { rekey: true } : {}), ...(rejoin ? { rejoin: true } : {}) }
        : replace
          ? { replace: true, expected_generation: replace }
          : {}),
    }),
  });
  if (res.status === 403) return { kind: "not_admin" };
  const body = (await res.json().catch(() => null)) as { message?: Registered } | null;
  if (!res.ok || !body?.message) return { kind: "failed", message: "" };
  return body.message;
}

/** 本机要不要一把新密钥：一个成员都没有（第一次、重装过），或有成员被服务端说密钥不再用（device_state），或本机的成员是别家公司的
 *  （改连本公司：桌面端新连接配好才断开原来那家，配对没成时原来的成员还在，教程问题第 10 条）。 */
export function needsKey(state: Pick<DesktopState, "members" | "site">): boolean {
  const here = membersHere(state);
  return !here.length || here.some((member) => !!member.device_state);
}

// 共用机器通道（ERP 站点，ADR-025）：员工用 ERP 账号在 CC 窗口里登录 ERP，本站按账号发一把只交给本机的 ``pcc_`` 密钥。
// 回 created（新电脑、或 rekey 换了新密钥，带 token）/ exists（这台已登记，只记下这次登录的人）/ removed（这台被移除过）。
async function registerCore(device: NonNullable<ThisComputer>, { rekey, rejoin }: { rekey?: boolean; rejoin?: boolean } = {}): Promise<Registered | Link> {
  const res = await fetch("/api/method/pearnly_core.cc_desktop.api.register", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": window.csrf_token ?? "" },
    body: JSON.stringify({
      request_key: crypto.randomUUID(),
      device_key: device.key,
      device_name: device.name,
      ...(rekey ? { rekey: true } : {}),
      ...(rejoin ? { rejoin: true } : {}),
    }),
  });
  const body = (await res.json().catch(() => null)) as { message?: Registered } | null;
  if (!res.ok || !body?.message) return { kind: "failed", message: "" };
  return body.message;
}

// 找 Express（还没连、没有数据根时，全机 + 局域网，要几十秒）：自动连接与设置里的连接页共用同一次（12-03 首装：两路各找一次，
// 后找完的把用户中途加 / 删的位置盖回去；桌面端也只跑一次）。正在找时设置页在 Express 那一行显示查找中。
let detecting: Promise<string[]> | null = null;
const detectWatchers = new Set<(on: boolean) => void>();

export function detectExpress(api: Desktop): Promise<string[]> {
  if (!detecting) {
    detecting = api
      .call("detect")
      .then((result) => result.roots ?? [])
      .finally(() => {
        detecting = null;
        detectWatchers.forEach((watch) => watch(false));
      });
    detectWatchers.forEach((watch) => watch(true));
  }
  return detecting;
}

export function onDetecting(watch: (on: boolean) => void): () => void {
  detectWatchers.add(watch);
  watch(detecting !== null);
  return () => void detectWatchers.delete(watch);
}

// 这个页面是哪个产品（useAutoConnect 记下，设置里的「连接」按钮照它走 Cowork 或共用通道）
let pageProduct: string | undefined;

/** 连接这台电脑。replace：这条连接正被另一台电脑用着时，用户确认改用这台（带那把密钥的代数，只属于旧版）；switchSite：断开原来连的别家公司。
 *
 * CC 桌面版 1.7.0 起（多台电脑，ADR-021）每次都带设备密钥登记（服务端记下这台电脑上最近登录 CC 的人，写账按它分派）：
 * - created：新电脑、或 rekey 换了新密钥 → 交给桌面端配对（同一条连接的成员换上新密钥，device_state 随之清掉）；
 * - exists：这台电脑在池里已有密钥。本机成员都好着 → 什么都不做；本机没有能用的成员（needsKey）→ 再带 rekey 登记一次
 *   换新密钥（12-14 起在连接可用名单里就能换；名单外的人服务端回 403，显示现有「需要管理员账号」）；
 * - update_needed：只回给不带设备密钥的旧版（池里已有新版认领过的电脑），提示更新 CC 桌面版；
 * - removed：这台电脑被「电脑」列表移除过，设置里写「电脑已移除」+「连接」；人点了「连接」（rejoin）才作为新电脑回来。
 * 签发人已用不了这条连接（名单收窄）时服务端自己换成本人签发的新钥、回 created（第 6 批审查第 1 条），页面照常配对。 */
export async function connectComputer(api: Desktop, options: { replace?: number; switchSite?: boolean; rejoin?: boolean } = {}) {
  if (link.kind === "connecting") return;
  setLink({ kind: "connecting" });
  try {
    const state = await api.state();
    if (channelOf(pageProduct) === "core") return await connectCore(api, state, options);
    let roots = state.express_roots ?? [];
    // 有 Express，只是它所在的服务器关着（D-107）：已经是 Express 成员的，或找的时候问不通的，照 Express 登记
    let away = membersHere(state).some((member) => member.kind !== "folder");
    if (!roots.length) {
      roots = await detectExpress(api);
      away ||= !roots.length && !!(await api.state()).express_offline;
    }
    const device = thisComputer(state);
    const express = roots.length > 0 || away;
    const stale = state.members.some((member) => member.device_state === "superseded");
    let found = await register(express, { replace: options.replace, device, rekey: !!device && stale, rejoin: options.rejoin });
    if (!("kind" in found) && found.status === "exists" && device && needsKey(state)) {
      found = await register(express, { device, rekey: true });
    }
    if ("kind" in found) return setLink(found);
    if (found.status === "in_use") return setLink({ kind: "in_use", generation: found.generation });
    if (found.status === "no_connection") return setLink({ kind: "no_connection" });
    if (found.status === "update_needed") return setLink({ kind: "update_needed" });
    if (found.status === "removed") return setLink({ kind: "removed" });
    // 改连本公司却没拿到新密钥：本站仍没有成员，算没连上（不回 idle，否则按钮原样回来像没反应）
    if (found.status === "exists") return setLink(options.switchSite ? { kind: "failed", message: "" } : { kind: "idle" });
    // 只有新发的密钥才交给桌面端；服务端将来的其他状态不带密钥，绝不拿 undefined 去配对
    if (found.status !== "created" || !found.token) return setLink({ kind: "failed", message: "" });
    const paired = await api.call("pair", { code: `${found.token}@${location.host}`, switch: !!options.switchSite });
    if (paired.other_site) return setLink({ kind: "other_site", site: paired.other_site });
    setLink(paired.ok ? { kind: "idle" } : { kind: "failed", message: paired.message ?? "" });
  } catch (caughtError) { reportCaught(caughtError, "desktop");
    setLink({ kind: "failed", message: "" });
  }
}

/** ERP 站点（共用机器通道，ADR-025）连接这台电脑：CC 桌面版 1.11.0 起才认 ``pcc_`` 配对码（features 含 sites），更旧的提示更新。 */
async function connectCore(api: Desktop, state: DesktopState, options: { switchSite?: boolean; rejoin?: boolean }) {
  const device = thisComputer(state);
  if (!device || !state.features?.includes(SITES)) return setLink({ kind: "update_needed" });
  const stale = membersHere(state).some((member) => member.device_state === "superseded");
  let found = await registerCore(device, { rekey: stale, rejoin: options.rejoin });
  if (!("kind" in found) && found.status === "exists" && needsKey(state)) found = await registerCore(device, { rekey: true });
  if ("kind" in found) return setLink(found);
  if (found.status === "removed") return setLink({ kind: "removed" });
  if (found.status === "exists") return setLink(options.switchSite ? { kind: "failed", message: "" } : { kind: "idle" });
  if (found.status !== "created" || !found.token) return setLink({ kind: "failed", message: "" });
  const paired = await api.call("pair", { code: `${found.token}@${location.host}`, switch: !!options.switchSite });
  if (paired.other_site) return setLink({ kind: "other_site", site: paired.other_site });
  setLink(paired.ok ? { kind: "idle" } : { kind: "failed", message: paired.message ?? "" });
}

/** 云端 Express（评估 2026-11-11 第 4.2 节「配对」）：桥为云端那台电脑生成了设备密钥，本站还没登记的由对话页照登记这台电脑
 *  的同一个接口登记（设备名是云端主机名），新发的令牌只交回桥存本机（cloud_token），不配对、不进地址栏。桥上没有这个站点的
 *  令牌，所以回 exists 时带 rekey 换新（同 needsKey）。每台云端电脑的每把设备密钥每个页面只自动试一次。 */
async function registerCloud(api: Desktop, tried: Set<string>) {
  const pending = (await api.call("cloud_pending")) as unknown as { links?: { host?: string; device?: { key?: string; name?: string } }[] };
  for (const item of pending.links ?? []) {
    const host = String(item.host ?? "");
    const device = { key: String(item.device?.key ?? ""), name: String(item.device?.name ?? "") };
    // 键带设备密钥：同页「移除」后重连是新密钥，要再登记一次（12-22 真机：只按主机记，重连被跳过、站点上没有这台云端电脑）
    const once = `cloud:${host}:${device.key}`;
    if (!host || !device.key || tried.has(once)) continue;
    tried.add(once);
    const send = (rekey: boolean) => (channelOf(pageProduct) === "core" ? registerCore(device, { rekey }) : register(true, { device, rekey }));
    let found = await send(false);
    if (!("kind" in found) && found.status === "exists") found = await send(true);
    if (!("kind" in found) && found.status === "created" && found.token) await api.call("cloud_token", { host, token: found.token });
  }
}

/** 对话页打开时（Cowork 站点、在桌面端里）：这台电脑还没连别家公司就登记一次。
 *
 * - 旧版（没有 devices）：照旧只在一个成员都没有时自动连；
 * - 1.7.0 起：每次打开都带设备密钥登记（成员都好着时服务端只记最近登录的人，回 exists，不换密钥）；之后本机状态变了
 *   （state().changed）、某个成员新被服务端说密钥不再用（device_state：superseded / claimed_elsewhere），马上再登记一次换新
 *   密钥——窗口开着就自己恢复，不等人点（第 5 批审查第 3 条留给第 6 批的二选一）。同一个成员的同一种
 *   状态只自动试一次，不来回重试；失败的留在设置「连接」里（需处理 + 重试）。 */
export function useAutoConnect(product: string | undefined) {
  useEffect(() => {
    // Cowork 站点照旧；ERP 站点（ADR-025）员工用 ERP 账号登录 CC 后同样每次打开登记这台电脑（共用机器通道）
    if (product !== "cowork" && product !== "erp") return;
    pageProduct = product;
    let alive = true;
    let off = () => {};
    const tried = new Set<string>();
    void desktop().then(async (api) => {
      if (!api || !alive) return;
      const state = await api.state();
      if (!state || !("members" in state)) return;
      const elsewhere = otherSite(state, product);
      if (elsewhere) {
        setLink({ kind: "other_site", site: elsewhere });
        // 那边已经用不了（staleElsewhere）：隔一会儿再看一次仍是，就自动改连本页站点；改连失败照常显示原因（不两边都断，桌面端新连接配好才断旧的）
        if (!staleElsewhere(state, product)) return;
        await new Promise((resolve) => setTimeout(resolve, STALE_RECHECK_MS));
        if (!alive) return;
        const again = await api.state();
        if (alive && again && "members" in again && otherSite(again, product) === elsewhere && staleElsewhere(again, product))
          await connectComputer(api, { switchSite: true });
        return;
      }
      for (const member of membersHere(state)) if (member.device_state) tried.add(`${member.id}:${member.device_state}`);
      if (!membersHere(state).length || thisComputer(state)) await connectComputer(api);
      if (alive && state.cloud_link) await registerCloud(api, tried).catch(withReport(() => undefined, "desktop"));
      if (!alive || !thisComputer(state)) return;
      off = api.onChanged(() => {
        void api.state().then((next) => {
          if (!alive || !next || !("members" in next) || otherSite(next, product)) return;
          if (next.cloud_link) void registerCloud(api, tried).catch(withReport(() => undefined, "desktop"));
          const fresh = membersHere(next).filter((m) => m.device_state && !tried.has(`${m.id}:${m.device_state}`));
          if (!fresh.length) return;
          for (const member of fresh) tried.add(`${member.id}:${member.device_state}`);
          void connectComputer(api);
        });
      });
    });
    return () => {
      alive = false;
      off();
    };
  }, [product]);
}

// 对话文字大小（设置 → 常规），只存在本机浏览器里
export type TextSize = "small" | "medium" | "large";
const TEXT_SIZE_KEY = "tomo-text-size";

export function textSize(): TextSize {
  try {
    const value = localStorage.getItem(TEXT_SIZE_KEY);
    return value === "small" || value === "large" ? value : "medium";
  } catch {
    return "medium";
  }
}

export function setTextSize(size: TextSize) {
  document.documentElement.dataset.textSize = size;
  try {
    localStorage.setItem(TEXT_SIZE_KEY, size);
  } catch {
    // 无痕窗口等存不了：本次照样生效
  }
}

document.documentElement.dataset.textSize = textSize();

// ---------------------------------------------------------------------------
// 桌面端窗口（同 Claude 桌面端：没有系统标题栏，菜单 / 侧栏 / 后退 / 前进与最小化 / 最大化 / 关闭都画在页面里）。
// 按钮经桥接调本机窗口（companion tomo_bridge 的 window 方法）；浏览器里这些都不出现。

/** 是否在 CC 桌面端窗口里。 */
export function isDesktopApp(): boolean {
  return Boolean(window.qt?.webChannelTransport);
}

// 要不要自己画标题栏：只有声明了无边框窗口的桌面端（1.4.1 起，桥接状态 window.frameless）。旧版桌面端仍有系统标题栏，
// 页面不画，免得两层标题栏、按钮点了没反应。
let frameless: boolean | null = isDesktopApp() ? null : false;
const framelessListeners = new Set<(value: boolean) => void>();
if (frameless === null) {
  void desktop()
    .then((api) => api?.state())
    .then((state) => (state as { window?: { frameless?: boolean } } | undefined)?.window?.frameless === true)
    .catch(withReport(() => false, "desktop"))
    .then((value) => {
      frameless = value;
      for (const cb of framelessListeners) cb(value);
    });
}

export function useFramelessWindow(): boolean {
  const [value, setValue] = useState(frameless === true);
  useEffect(() => {
    if (frameless !== null) return setValue(frameless);
    framelessListeners.add(setValue);
    return () => void framelessListeners.delete(setValue);
  }, []);
  return value;
}

export type WindowAction = "minimize" | "maximize" | "close" | "move" | "zoom" | "state";

/** 窗口操作；回 { maximized } 给最大化按钮换图标。 */
export async function windowAction(action: WindowAction, args: Record<string, unknown> = {}): Promise<{ maximized?: boolean }> {
  const api = await desktop();
  if (!api) return {};
  const result = (await api.call("window", { action, ...args })) as { maximized?: boolean };
  return result ?? {};
}
