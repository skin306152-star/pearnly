// 设置（同 Claude：左下角菜单 →「设置」，或 Ctrl+,）。左边分栏（同侧栏导航行 .cc-nav-item 与组标题 .cc-section-label），右边内容：
//
//   常规      — 主题、对话字体、对话文字大小、对话记录宽度、动效、语言（同 Claude 设置的「外观」）、通知（浏览器 / 手机推送）
//   连接      — 只在浏览器里（Cowork 站点）出现：最上面「MR.ERP」一行（components/mrerp-connect.tsx，产品声明了才出），下面池里的
//               电脑（一台一行）、在不在线；Express 的连接、文件夹只在电脑上的 CC 里改。深链接 ?settings=connections 打开这一栏。
//               第 6 批（ADR-021）：登记人或管理员可在「···」移除一台电脑；管理员另有 Express 的「全所可用」开关，
//               关掉以后按成员名单（MR.ERP 没有这个开关）
//   此电脑    — 只在 CC 桌面端出现（lib/desktop.ts 的 desktop()）：
//     连接    — 最上面「MR.ERP」一行（同浏览器）；Express 位置下面「云端 Express」一行（components/cloud-express.tsx）；这台电脑连的公司（登录的账号自动连上，不用配对码）、Express 数据文件夹（Express 授权留在这里）；
//               下面「电脑」同浏览器里的「连接」（池里每台电脑、移除、全所可用）
//
// 单据文件夹改在公司主档页按公司选（ADR-020，只在 CC 桌面版里经原生选择框）：桌面版声明了 company_folders 时这里不再有
// 「网页可读取的文件夹」，只在还有以前授权、现在没人用的文件夹（state().legacy_roots）时多一行「以前授权的文件夹」可移除；
// 1.6.0 以前的桌面版没有 company_folders，保留原来的文件夹块过渡。
//     系统    — 开机自动启动、CC 开着时保持电脑唤醒 / 用电池时也保持（同 Claude，companion keep_awake.py；旧版桌面端没有这两项就不显示）、
//               快捷提问、版本与更新、日志
//
// 桌面端托盘「连接与设置」直接打开「连接」一栏（window.tomo.settings）。

import { CheckIcon, FolderIcon, HardDriveIcon, MonitorIcon, MoonIcon, MoreHorizontalIcon, PlugIcon, Settings2Icon, SunIcon, XIcon } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { DropdownMenu, menuOffset } from "@/components/ui/menu";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import {
  COMPANY_FOLDERS,
  connectComputer,
  EXPRESS_PLACES,
  PLACE_CHANNELS,
  currentLink,
  type Desktop,
  type DesktopState,
  desktop,
  detectExpress,
  type Link,
  membersHere,
  onDetecting,
  onLink,
  otherSite,
  setTextSize,
  type TextSize,
  textSize,
} from "@/lib/desktop";
import { useInstallGuide } from "@/components/install-prompt";
import { Caret, CloudExpressRow } from "@/components/cloud-express";
import { MrerpRow } from "@/components/mrerp-connect";
import { type LogState, LogsLine, LogsMenu, logsKey, useComputerLogs } from "@/components/computer-logs";
import { Shortcut } from "@/components/shortcut";
import { type ChatFont, type ChatWidth, type Motion, pref, setPref, type Theme } from "@/lib/appearance";
import { chooseLanguage, postMethod, shownError, siteFetch } from "@/lib/frappe";
import { giveFocusBack, opener } from "@/lib/focus-return";
import { useProfile } from "@/lib/profile";
import { useProjects } from "@/lib/managed-agents/projects";
import { syncPush, usePush } from "@/lib/push";
import { cn } from "@/lib/utils";
import { co, dayLabel, lang, LANGUAGES, st, t } from "../i18n";
import { Marquee } from "@/components/ui/marquee";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { reportCaught, withReport } from "../lib/caught";

type Section = "general" | "connections" | "system";

// 设置关掉后焦点回到打开它的控件；那个控件不在了（菜单项随菜单卸下、窄屏藏起）或没记到（焦点在 BODY 时按 Ctrl+,、Safari
// 鼠标点按钮不拿焦点）就先回齿轮、齿轮不在再回用户菜单按钮（按这个先后，不按页面上的先后：用户菜单按钮排在齿轮前面）
const SETTINGS_BACK = ['[data-slot="cc-settings-button"]', '[data-slot="cc-user-menu"]'] as const;


// map: settings
export function Settings() {
  const [open, setOpen] = useState(false);
  const [section, setSection] = useState<Section>("general");
  // 谁打开的（齿轮、用户菜单里的「设置」、Ctrl+,、公司页的按钮）：关掉后焦点还给它（第 6 轮：没有 Trigger，组件库关掉时
  // 还焦点找不到去处，Esc 关掉后焦点落到 BODY）
  const back = useRef<HTMLElement | null>(null);
  const content = useRef<HTMLDivElement>(null);
  const remember = () => {
    const from = opener();
    if (!content.current?.contains(from)) back.current = from; // 开着时再按 Ctrl+, 不算
  };
  const [api, setApi] = useState<Desktop | null>(null);

  useEffect(() => {
    void desktop().then((found) => {
      setApi(found);
      void found?.call("lang"); // 托盘与通知跟对话页同一种语言
    });
  }, []);

  useEffect(() => {
    const show = (event: Event) => {
      const wanted = String((event as CustomEvent).detail || "general") as Section;
      setSection(["general", "connections", "system"].includes(wanted) ? wanted : "general");
      remember();
      setOpen(true);
    };
    const key = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key === ",") {
        event.preventDefault();
        remember();
        setOpen(true);
      }
    };
    window.addEventListener("tomo-settings", show);
    window.addEventListener("keydown", key);
    // 深链接 ?settings=<一栏>（Cowork Desk 的 MR.ERP「连接」新开一页到这里，用户 11-07 连接只留一个入口）：打开那一栏，地址里去掉
    const wanted = new URL(location.href).searchParams.get("settings");
    if (wanted) {
      const url = new URL(location.href);
      url.searchParams.delete("settings");
      history.replaceState(history.state, "", url.pathname + url.search + url.hash);
      show(new CustomEvent("tomo-settings", { detail: wanted }));
    }
    return () => {
      window.removeEventListener("tomo-settings", show);
      window.removeEventListener("keydown", key);
    };
  }, []);

  // 浏览器里打开（没有桌面端）：产品声明了电脑列表（connect.computers）才给只读的「连接」看连着哪台电脑；改只在电脑上的 CC 里
  // （用户 2026-10-10；按声明不按产品名，欠账 B50）
  // hook 无条件调用：api 由空变有值时短路会少调一次 hook，React 报 #300 整页白屏（11-20 release-20261120-0939 全部桌面版窗口）
  const declared = useProjects((s) => s.connect.computers);
  const web = !api && !!declared;
  const current = !api && !(web && section === "connections") && section !== "general" ? "general" : section;
  const titles: Record<Section, string> = { general: st.general, connections: st.connections, system: st.system };

  return (
    <DialogPrimitive.Root open={open} onOpenChange={setOpen}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="cc-overlay z-(--cc-z-modal)" />
        <DialogPrimitive.Content
          ref={content}
          aria-describedby={undefined}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            giveFocusBack(back.current, SETTINGS_BACK);
          }}
          data-size="settings"
          className="cc-dialog cc-modal fixed left-1/2 z-(--cc-z-modal-top) flex -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden md:flex-row"
        >
          <nav className="flex shrink-0 gap-(--cc-space-2) overflow-x-auto border-b bg-app p-(--cc-space-12) md:w-(--cc-settings-nav-w) md:flex-col md:border-r md:border-b-0">
            <DialogPrimitive.Title className="cc-section-label hidden md:block">
              {st.settings}
            </DialogPrimitive.Title>
            <NavItem active={current === "general"} onClick={() => setSection("general")} icon={<Settings2Icon />}>
              {st.general}
            </NavItem>
            {web && (
              <NavItem active={current === "connections"} onClick={() => setSection("connections")} icon={<PlugIcon />}>
                {st.connections}
              </NavItem>
            )}
            {api && (
              <>
                <div className="cc-section-label hidden md:block">{st.thisComputer}</div>
                <NavItem active={current === "connections"} onClick={() => setSection("connections")} icon={<PlugIcon />}>
                  {st.connections}
                </NavItem>
                <NavItem active={current === "system"} onClick={() => setSection("system")} icon={<MonitorIcon />}>
                  {st.system}
                </NavItem>
              </>
            )}
          </nav>
          <main className="min-h-0 min-w-0 flex-1 overflow-y-auto px-(--cc-settings-px) py-(--cc-settings-py) md:px-(--cc-settings-px-wide) md:py-(--cc-settings-py-wide)">
            <h2 className="mb-(--cc-space-24) font-medium text-xl">{titles[current]}</h2>
            {current === "general" && <General />}
            {current === "connections" && api && <Connections api={api} />}
            {current === "connections" && web && <WebConnections />}
            {current === "system" && api && <System api={api} />}
          </main>
          {/* 关闭同其他弹窗的 ×：图标按钮（电脑 32、图标 20；手机 44） */}
          <DialogPrimitive.Close aria-label={t("close")} className="cc-icon-btn absolute top-(--cc-settings-close) right-(--cc-settings-close)">
            <XIcon />
          </DialogPrimitive.Close>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}

function NavItem({ active, onClick, icon, children }: { active: boolean; onClick: () => void; icon: ReactNode; children: ReactNode }) {
  return (
    // 同侧栏导航行（.cc-nav-item）：行高按变体（网页 32、桌面窗口 30、手机 44）、圆角 8、20 的图标放在 28 的前导槽；
    // 窄屏左栏横排，宽度随内容（w-auto）
    <button type="button" onClick={onClick} data-active={active || undefined} className="cc-nav-item w-auto shrink-0 whitespace-nowrap">
      <span className="cc-nav-icon">{icon}</span>
      {children}
    </button>
  );
}

function Heading({ children }: { children: ReactNode }) {
  return <h3 className="mt-(--cc-settings-section-pt) mb-(--cc-settings-section-pb) font-medium text-(length:--cc-text-heading) first:mt-0">{children}</h3>;
}

function Row({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="cc-settings-row" data-field="">
      <div className="min-w-0 text-body">{label}</div>
      <div className="flex min-w-0 items-center gap-(--cc-space-8)">{children}</div>
    </div>
  );
}

// 分段选择（同 Claude 设置）：带图标的只显示图标（如主题），文字放进提示与读屏
function Segmented<T extends string>({ value, options, onChange }: { value: T; options: [T, string, ReactNode?][]; onChange: (v: T) => void }) {
  return (
    <div className="flex rounded-lg bg-muted p-(--cc-space-2)">
      {options.map(([key, label, icon]) => (
        <button
          key={key}
          type="button"
          onClick={() => onChange(key)}
          title={icon ? label : undefined}
          aria-label={icon ? label : undefined}
          aria-pressed={value === key}
          className={cn(
            // 选中的那一格带 shadow-sm（盖过 base 层的聚焦兜底），聚焦描边自己写
            // 文字格与图标格一样高 28（手机点按区 44）
            "cc-tap flex h-(--cc-control-sm) items-center justify-center rounded-md px-(--cc-space-12) py-(--cc-space-4) text-body [&_svg]:size-(--cc-icon-sm) focus-visible:shadow-focus",
            value === key ? "bg-surface shadow-sm" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {icon ?? label}
        </button>
      ))}
    </div>
  );
}

/** 开关（同 Claude 设置，globals.css 的 .cc-switch：40×24、圆点回弹）：定时任务表单的「前一天提醒」也用这一个。 */
export function Switch({ checked, onChange, label, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="cc-switch"
    />
  );
}

// ── 常规 ──

function General() {
  const [size, setSize] = useState<TextSize>(textSize());
  const [theme, setTheme] = useState<Theme>(pref("theme"));
  const [font, setFont] = useState<ChatFont>(pref("font"));
  const [width, setWidth] = useState<ChatWidth>(pref("width"));
  const [motion, setMotion] = useState<Motion>(pref("motion"));
  return (
    <>
      <Heading>{st.appearance}</Heading>
      <Row label={st.theme}>
        <Segmented
          value={theme}
          options={[["system", st.themeSystem, <MonitorIcon />], ["light", st.themeLight, <SunIcon />], ["dark", st.themeDark, <MoonIcon />]]}
          onChange={(value) => {
            setTheme(value);
            setPref("theme", value);
          }}
        />
      </Row>
      <Row label={st.chatFont}>
        <Segmented
          value={font}
          options={[["serif", st.fontSerif], ["sans", st.fontSans]]}
          onChange={(value) => {
            setFont(value);
            setPref("font", value);
          }}
        />
      </Row>
      <Row label={st.textSize}>
        <Segmented
          value={size}
          options={[["small", st.small], ["medium", st.medium], ["large", st.large]]}
          onChange={(value) => {
            setSize(value);
            setTextSize(value);
          }}
        />
      </Row>
      <Row label={st.chatWidth}>
        <Segmented
          value={width}
          options={[["narrow", st.narrow], ["medium", st.medium], ["wide", st.wide]]}
          onChange={(value) => {
            setWidth(value);
            setPref("width", value);
          }}
        />
      </Row>
      <Row label={st.motion}>
        <Segmented
          value={motion}
          options={[["system", st.motionSystem], ["reduce", st.motionReduce]]}
          onChange={(value) => {
            setMotion(value);
            setPref("motion", value);
          }}
        />
      </Row>
      <Row label={t("language")}>
        <Segmented value={lang} options={LANGUAGES.map((l) => [l.code, l.label] as [string, string])} onChange={(code) => void chooseLanguage(code)} />
      </Row>
      <Notifications />
    </>
  );
}

// 推送通知（lib/push.ts）：这一行一直在（CC 桌面端窗口除外：系统通知由桌面端自己弹）。能开就是开 / 关；开不了开关灰着，
// 下面一行说原因：iPhone / iPad 在浏览器页签里 → 先添加到主屏幕（点这句打开添加步骤）；拒绝过 → 只能去设置里改；
// 浏览器没有网页推送 → 此设备不支持。还没同步完（unknown）开关灰着、不给原因，打开设置时再同步一次。
export function Notifications() {
  const push = usePush();
  const showGuide = useInstallGuide();
  useEffect(() => void syncPush(), []);
  if (push.state === "desktop") return null;
  const usable = push.state === "on" || push.state === "off";
  const note = "text-muted-foreground text-caption";
  return (
    <Row
      label={
        <>
          {st.notifications}
          {usable && push.failure && <div className="text-danger text-caption">{push.failure}</div>}
          {push.state === "install" && (
            <button type="button" className={cn(note, "cc-tap flex items-center text-start underline underline-offset-(--cc-link-offset)")} onClick={showGuide}>
              {st.notificationsAddToHome}
            </button>
          )}
          {push.state === "denied" && <div className={note}>{st.notificationsBlocked}</div>}
          {push.state === "unsupported" && <div className={note}>{st.notificationsUnsupported}</div>}
        </>
      }
    >
      {/* 打开要在点击里直接订阅（iPhone 的用户手势），不能先等别的 */}
      <Switch
        checked={push.state === "on"}
        disabled={!usable}
        label={st.notifications}
        onChange={(on) => void (on ? push.enable() : push.disable())}
      />
    </Row>
  );
}

// ── 此电脑：本机状态（开着就每 2 秒刷新一次，本机有变化也马上刷新） ──

function useDesktopState(api: Desktop) {
  const [state, setState] = useState<DesktopState | null>(null);
  const refresh = useCallback(() => void api.state().then((s) => s && "members" in s && setState(s)), [api]);
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 2000);
    const off = api.onChanged(refresh);
    return () => {
      clearInterval(timer);
      off();
    };
  }, [api, refresh]);
  return { state, refresh };
}

function useAction(api: Desktop, refresh: () => void) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const run = useCallback(
    async (name: string, method: string, args?: Record<string, unknown>) => {
      setBusy(name);
      setError("");
      const result = await api.call(method, args);
      setBusy("");
      if (!result.ok && !result.cancelled) setError(result.message || st.failed);
      refresh();
      return result;
    },
    [api, refresh],
  );
  return { busy, error, setError, run };
}

// 这台电脑在本站的连接（登录的账号，2026-10-10 起不用配对码）：公司一行、Express 数据文件夹（旧桌面版另有网页可读取的文件夹）。
// 公司下可能有 Express 和 MR.ERP 两个成员（旧配对留下的），合成一行；文件夹记在 Express 成员上，没有才记在 MR.ERP 上。
// CC 桌面版 1.11.0 起一台电脑可以同时连一个 Cowork 站点和一个 ERP 站点（ADR-025）：这里只列连着本站的成员。

function useLink() {
  const [value, setValue] = useState<Link>(currentLink());
  useEffect(() => onLink(setValue), []);
  return value;
}

export function Connections({ api }: { api: Desktop }) {
  const { state, refresh } = useDesktopState(api);
  const product = useProfile()?.product;
  const { busy, error, setError, run } = useAction(api, refresh);
  const linkState = useLink();
  const [scanned, setScanned] = useState(false);
  const [openLocal, setOpenLocal] = useState(false);
  // 正在找 Express（自动连接或这里发起的，同一次，detectExpress）
  const [detecting, setDetecting] = useState(false);
  useEffect(() => onDetecting(setDetecting), []);

  useEffect(() => {
    // 还没连也没找到 Express：后台找一次（读共享盘较慢）；自动连接正在找就等它那一次，不另找
    if (state && !scanned && !state.members.length && !state.express_roots.length) {
      setScanned(true);
      void detectExpress(api).then(refresh);
    }
  }, [state, scanned, api, refresh]);

  if (!state) return null;
  const members = membersHere(state);
  // 本产品的通道上连着别的站点（同一种只连一家）：「改连本公司」
  const elsewhere = otherSite(state, product);
  const main = members.find((m) => m.kind !== "folder") ?? members[0];
  const roots = state.express_roots;
  const offline = !!state.express_offline && !(busy === "scan" || detecting); // 电脑连着、账套所在的服务器连不上（D-107）
  // 查找中只写在这一行：全机查找、「重新查找」时；添加位置时写在「添加文件夹」按钮上，这一行照旧显示已有的年度
  const express =
    busy === "scan" || detecting
      ? st.scanning
      : !roots.length
        ? offline ? st.expressOffline : st.expressMissing
        : roots.length > 1
          ? st.years(roots[0], roots.length)
          : roots[0];
  const relink = !!main && (!!main.device_state || linkState.kind === "removed");
  // 文件夹随公司选（1.6.0 起）：设置里只剩以前授权、现在没人用的那几个可移除
  const companyFolders = !!state.features?.includes(COMPANY_FOLDERS);
  const legacy = state.legacy_roots ?? [];
  const connect = (options?: Parameters<typeof connectComputer>[1]) => {
    setError("");
    void connectComputer(api, options).then(refresh);
  };
  // 「Express 位置」（CC 桌面版 1.12.0，用户 10-24）：添加 / 移除盘或文件夹；旧版桌面端只有「更换…」
  const placesFeature = !!state.features?.includes(EXPRESS_PLACES);
  const places = state.express_places ?? [];
  const expressMembers = members.some((m) => m.kind !== "folder");
  // 每个位置给哪几种成员读（CC 桌面版 1.12.17，11-07 共用电脑隔离）：只有桌面端说要摆（show）时才出现
  const placeChannels = state.features?.includes(PLACE_CHANNELS) && state.place_channels?.show ? state.place_channels : null;
  // 位置下面有哪些年度（1.12.19 起桌面端给，11-08 KORN：清单只写 P:\，看不出里面有哪些年度）：写相对位置的名字（P:\ 下的 69EXP），
  // 位置本身就是年度文件夹时不写
  const yearsOf = (path: string) =>
    (state.place_years?.find((row) => row.path === path)?.years ?? [])
      .map((root) => (root.toLowerCase().startsWith(path.toLowerCase()) ? root.slice(path.length).replace(/^[\\/]+/, "") : root))
      .filter(Boolean);
  const byPlace = (path: string) => placeChannels?.places.find((row) => row.path === path)?.channels ?? (placeChannels ? [] : null);
  // 默认就读的成员（defaults，1.12.18 起桌面端给；旧版没有时当所有成员）仅剩的这一个位置：不能勾掉（勾掉它就一个账套都没有了；
  // 桌面端同样拒）。默认不读、后来勾上的（共用电脑上的 ERP）可以勾回 0 个位置，同初始状态（11-08）
  const onlyPlaceOf = (name: string, path: string) =>
    (placeChannels?.defaults ?? [name]).includes(name)
    && (placeChannels?.places ?? []).filter((row) => row.channels.includes(name)).every((row) => row.path === path);
  const pickRoots = async () => {
    const result = await run("add", placesFeature ? "add_place" : "pick_roots");
    if (result.ok && !members.length) connect(); // 找到 Express 就接着连上
  };
  // 需更新（旧版在已有新版电脑的池里登记，服务端回 update_needed）：桌面端在系统浏览器打开官网下载
  const download = () => void run("download", "download_update");

  // 本地 Express 一行（用户 12-16 第二版）：收起时只这一行，点开才列已添加的文件夹；还没找到 Express 时一直开着（要在这里选文件夹）
  const showExpress = roots.length > 0 || !members.length || members.some((m) => m.kind !== "folder");
  const localOpen = openLocal || !roots.length;

  return (
    <>
      {/* 每类一行（用户 12-16）：MR.ERP（产品声明了 connect.mrerp 才出）→ 本地 Express → 云端 Express → 电脑 */}
      <MrerpRow indent />
      <Collapsible open={localOpen} onOpenChange={setOpenLocal}>
        <div data-marquee-host="" className="cc-settings-row" data-slot="cc-local-express-row">
          <CollapsibleTrigger disabled={!roots.length} className="cc-tap flex min-w-0 flex-1 items-center gap-(--cc-space-12) text-start">
            <Caret />
            <HardDriveIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1">
              <Marquee as="span" className="block truncate text-body">{t("localExpress")}</Marquee>
              {/* 名下：连接状态 · 站点（原来单独的站点行并进来，12-16）；查找中、没找到 Express 也写在这里 */}
              <span className="flex min-w-0 items-center gap-(--cc-space-6) text-caption" data-slot="cc-local-express-status">
                {busy === "scan" || detecting ? (
                  <span className="text-muted-foreground">{st.scanning}</span>
                ) : !roots.length && showExpress && !offline ? (
                  <span className="text-danger">{st.expressMissing}</span>
                ) : main && !relink ? (
                  <span className="cc-status-line" data-status={main.status}>
                    <span className="cc-status-dot" />
                    {st.status[main.status] ?? main.status}
                  </span>
                ) : null}
                {offline && (
                  <span className="shrink-0 text-danger" data-slot="cc-local-express-offline">
                    {(main && !relink ? "· " : "") + st.expressOffline}
                  </span>
                )}
                <Marquee as="span" className="min-w-0 truncate text-muted-foreground">
                  {(busy === "scan" || detecting || offline || (!roots.length && showExpress) || (main && !relink) ? "· " : "") + (elsewhere || location.host)}
                </Marquee>
              </span>
            </span>
          </CollapsibleTrigger>
          {/* 成员的密钥被服务端说不再用（device_state，多台电脑 ADR-021）：对话页已自动重新登记过一次；没成的在这里看到原因
              （被另一台电脑认领 = 现有「已在另一台电脑连接」）、点「重试」再登记。这台电脑被「电脑」列表移除过（登记回 removed）：
              写「电脑已移除」，点「连接」才作为新电脑回来（第 6 批审查第 2、8 条） */}
          {/* 行上的动作按钮（.cc-settings-actions，云端 Express 一行同一套）：窄屏换到行名下一行，不压住行名（用户 12-17 375 宽） */}
          <div className="cc-settings-actions" data-slot="cc-local-express-actions">
            {main && relink && (
              <LinkAction link={linkState} deviceState={main.device_state} onConnect={connect} onDownload={download} disabled={!!busy} />
            )}
            {!main && !elsewhere && <LinkAction link={linkState} onConnect={connect} onDownload={download} disabled={!!busy} />}
            {showExpress && (
              <>
                <button type="button" className="cc-btn" disabled={!!busy || detecting} onClick={() => void run("scan", "rescan")}>
                  {st.findAgain}
                </button>
                <button type="button" className="cc-btn" disabled={!!busy} onClick={() => void pickRoots()}>
                  {busy === "add" ? st.scanning : placesFeature ? st.addFolder : st.change}
                </button>
              </>
            )}
          </div>
          {main && (
          <DropdownMenu.Root onOpenChange={(o) => o && setError("")}>
              <DropdownMenu.Trigger
                disabled={!!busy}
                aria-label={t("more")}
                className="cc-row-btn cc-tap"
              >
                <MoreHorizontalIcon />
              </DropdownMenu.Trigger>
              <DropdownMenu.Portal>
                {/* 同其他菜单（.cc-menu）；盖在设置弹窗（z 71）上面 */}
                <DropdownMenu.Content align="end" sideOffset={menuOffset()} className="cc-menu z-(--cc-z-confirm) min-w-(--cc-menu-w-md)">
                  <DropdownMenu.Item
                    className="cc-menu-item"
                    onSelect={() => void Promise.all(members.map((m) => api.call("pause", { id: m.id, paused: !main.paused }))).then(refresh)}
                  >
                    {main.paused ? st.resume : st.pause}
                  </DropdownMenu.Item>
                  <DropdownMenu.Separator className="cc-menu-sep" />
                  <DropdownMenu.Item
                    className="cc-menu-item"
                    data-danger=""
                    onSelect={() => void Promise.all(members.map((m) => api.call("remove", { id: m.id }))).then(refresh)}
                  >
                    {st.disconnect}
                  </DropdownMenu.Item>
                </DropdownMenu.Content>
              </DropdownMenu.Portal>
            </DropdownMenu.Root>
          )}
        </div>
        {elsewhere && (
          <div className="cc-settings-row justify-end">
            {/* 点了改连的每种结局都要看得见（12-14 线上：服务端回 403「需要管理员账号」时这一行只把按钮放回来，像没反应）：
                  还没点（idle / other_site）只有按钮；其余同上面那一行的连接动作，再点时照旧带 switchSite */}
            {linkState.kind === "idle" || linkState.kind === "other_site" ? (
                <button type="button" className="cc-btn" disabled={!!busy} onClick={() => connect({ switchSite: true })}>
                  {st.switchTo(location.host)}
                </button>
            ) : (
                <LinkAction
                  link={linkState}
                  onConnect={(options) => connect({ ...options, switchSite: true })}
                  onDownload={download}
                  disabled={!!busy}
                />
            )}
          </div>
        )}
        <CollapsibleContent data-slot="cc-local-express-folders">
          {/* 旧版桌面端（没有「Express 位置」）：只写授权的数据根，同原来那一行 */}
          {!placesFeature && roots.length > 0 && (
            <div data-marquee-host="" className="cc-settings-row ps-(--cc-settings-indent) text-body">
              <FolderIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
              <Marquee className="min-w-0 flex-1 truncate text-muted-foreground" title={express}>
                {express}
              </Marquee>
            </div>
          )}
          {/* 「Express 位置」：只读这些盘 / 文件夹下的 Express 年度和账套（Cowork 与 ERP 共用）；有 Express 成员时至少留一个 */}
      {placesFeature &&
        places.map((path) => {
          const removable = !(expressMembers && places.length <= 1);
          const remove = () => void run("roots", "remove_place", { path });
          const readers = byPlace(path);
          const years = yearsOf(path);
          return (
            <div key={path} data-marquee-host="" className="cc-settings-row ps-(--cc-settings-indent) text-body" data-slot="cc-local-place">
              <FolderIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1">
                <Marquee as="span" className="block truncate" title={path}>
                  {path}
                </Marquee>
                {/* 名下一行小字：给谁读（同一台电脑连着 Cowork 与 ERP，11-07 共用电脑隔离）· 年度。年度不另起一块、不再点开
                    （用户 12-17「放进去」）：单行，放不下时渐隐、鼠标放上去自动滚动（Marquee，同全站） */}
                {(!!readers?.length || years.length > 0) && (
                  <Marquee as="span" className="block truncate text-muted-foreground text-caption" data-slot="cc-local-place-years">
                    {[(readers ?? []).map(channelName).join(" · "), years.join(" ")].filter(Boolean).join(" · ")}
                  </Marquee>
                )}
              </span>
              {readers ? (
                <PlaceMenu
                  readers={readers}
                  members={placeChannels?.members ?? []}
                  locked={(name) => readers.includes(name) && onlyPlaceOf(name, path)}
                  disabled={!!busy}
                  removable={removable}
                  onToggle={(name, on) => void run("roots", "place_channels", {
                    path, channels: on ? [...readers, name] : readers.filter((item) => item !== name),
                  })}
                  onRemove={remove}
                />
              ) : (
                <button
                  type="button"
                  aria-label={st.remove}
                  title={st.remove}
                  disabled={!!busy || !removable}
                  onClick={remove}
                  className="cc-row-btn cc-tap"
                >
                  <XIcon />
                </button>
              )}
            </div>
          );
        })}
      {companyFolders && legacy.length > 0 && (
        <>
          <div className="mt-(--cc-settings-section-pt)">
            <Heading>{st.earlierFolders}</Heading>
          </div>
          {legacy.map((root) => (
            <div data-marquee-host="" key={`${root.member}-${root.id}`} className="cc-settings-row text-body">
              <FolderIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
              <Marquee className="min-w-0 flex-1 truncate" title={root.path}>
                {root.path}
              </Marquee>
              <button
                type="button"
                aria-label={st.remove}
                title={st.remove}
                disabled={!!busy}
                onClick={() => void run("folder", "remove_folder", { id: root.member, path: root.path })}
                className="cc-row-btn cc-tap"
              >
                <XIcon />
              </button>
            </div>
          ))}
        </>
      )}

      {!companyFolders && main && main.folders !== null && (
        <>
          <div className="mt-(--cc-settings-section-pt) flex items-center justify-between">
            <Heading>{st.folders}</Heading>
            <button type="button" className="cc-btn" disabled={!!busy} onClick={() => void run("folder", "add_folder", { id: main.id })}>
              {st.addFolder}
            </button>
          </div>
          {!main.folders.length && <p className="py-(--cc-space-12) text-muted-foreground text-body">{st.noFolders}</p>}
          {main.folders.map((path) => (
            <div data-marquee-host="" key={path} className="cc-settings-row text-body">
              <FolderIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
              <Marquee className="min-w-0 flex-1 truncate" title={path}>
                {path}
              </Marquee>
              <button
                type="button"
                aria-label={st.remove}
                title={st.remove}
                disabled={!!busy}
                onClick={() => void run("folder", "remove_folder", { id: main.id, path })}
                className="cc-row-btn cc-tap"
              >
                <XIcon />
              </button>
            </div>
          ))}
        </>
      )}
        </CollapsibleContent>
      </Collapsible>

      {/* 「云端 Express」一行（步 E，用户 11-16；12-16 起同本地一样点开看文件夹，所有部署都出）；旧版桌面端没有这几个桥动作时不出 */}
      <CloudExpressRow api={api} />
      {error && <p className="mt-(--cc-space-12) text-danger text-body">{error}</p>}

      <PoolComputers inDesktop />
    </>
  );
}

/** 还没连上时公司一行右边：正在连接 / 被另一台电脑用着（改用这台）/ 不是管理员 / 失败重试 / 电脑已移除 / 连接。
 *  deviceState：成员的密钥被服务端说不再用（claimed_elsewhere = 同一配对码被另一台电脑认领，写现有「已在另一台电脑连接」；
 *  superseded 写「未连接」），都给「重试」。 */
/** 位置的通道名在界面上写产品名（不翻译）：cowork = Cowork 站点，core = ERP 站点。 */
const channelName = (name: string) => (name === "core" ? "ERP" : "Cowork");

/** 同时连着 Cowork 与 ERP 时一个位置行尾的「···」：两种成员各一个勾（勾上 = 这个位置下的账套报给它）、移除位置。
 *  勾选项同侧栏分组的写法（menuitemcheckbox，点了菜单不关）。 */
function PlaceMenu({ readers, members, locked, disabled, removable, onToggle, onRemove }: {
  readers: string[]; members: string[]; locked: (name: string) => boolean; disabled: boolean; removable: boolean;
  onToggle: (name: string, on: boolean) => void; onRemove: () => void;
}) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger disabled={disabled} aria-label={t("more")} className="cc-row-btn cc-tap">
        <MoreHorizontalIcon />
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="end" sideOffset={menuOffset()} className="cc-menu z-(--cc-z-confirm) min-w-(--cc-menu-w-md)">
          {members.map((name) => (
            <DropdownMenu.CheckboxItem
              key={name}
              className="cc-menu-item"
              data-slot="cc-place-channel"
              checked={readers.includes(name)}
              disabled={locked(name)}
              onCheckedChange={(on) => onToggle(name, on === true)}
              onSelect={(event) => event.preventDefault()}
            >
              <Marquee className="min-w-0 flex-1 truncate">{channelName(name)}</Marquee>
              <DropdownMenu.ItemIndicator asChild>
                <CheckIcon />
              </DropdownMenu.ItemIndicator>
            </DropdownMenu.CheckboxItem>
          ))}
          <DropdownMenu.Separator className="cc-menu-sep" />
          <DropdownMenu.Item className="cc-menu-item" data-danger="" disabled={!removable} onSelect={onRemove}>
            {st.remove}
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

export function LinkAction({ link, deviceState = "", onConnect, onDownload, disabled }: {
  link: Link; deviceState?: string; onConnect: (o?: { replace?: number; rejoin?: boolean }) => void; onDownload: () => void;
  disabled: boolean;
}) {
  const note = (text: string, tone = "text-muted-foreground") => <span className={cn("text-body", tone)}>{text}</span>;
  if (link.kind === "connecting") return note(st.connecting);
  if (link.kind === "not_admin") return note(st.notAdmin);
  // 这台是旧版、池里已有新版认领过的电脑（服务端不让旧版顶掉新版）：更新 CC 桌面版
  if (link.kind === "update_needed")
    return (
      <>
        {note(st.needsUpdate, "text-danger")}
        <button type="button" className="cc-btn" disabled={disabled} onClick={onDownload}>
          {st.downloadNew}
        </button>
      </>
    );
  // 这台电脑被「电脑」列表移除过：人点「连接」才作为新电脑回来（rejoin）
  if (link.kind === "removed")
    return (
      <>
        {note(co.folderGone, "text-danger")}
        <button type="button" className="cc-btn" disabled={disabled} onClick={() => onConnect({ rejoin: true })}>
          {st.connect}
        </button>
      </>
    );
  if (link.kind === "in_use")
    return (
      <>
        {note(st.inUse)}
        <button type="button" className="cc-btn" disabled={disabled} onClick={() => onConnect({ replace: link.generation })}>
          {st.useHere}
        </button>
      </>
    );
  return (
    <>
      {link.kind === "failed"
        ? note(link.message || st.linkFailed, "text-danger")
        : note(deviceState === "claimed_elsewhere" ? st.inUse : st.notConnected)}
      <button type="button" className="cc-btn" disabled={disabled} onClick={() => onConnect()}>
        {link.kind === "failed" || deviceState ? st.retry : st.connect}
      </button>
    </>
  );
}

// ── 浏览器里：只读的连接（连着哪台电脑、在不在线；pearnly_cowork.folder_intake.api.computers）。文件夹在公司主档页看 ──

// update_blocked：这台电脑的 CC 桌面版自动更新被 Windows 拦下（被拦的版本 + 时刻，UTC；服务端 connections/desktop_update.py）
// 第 6 批（ADR-021）：id = 电脑编号（「···」移除用）、can_remove = 本人是登记人或管理员（10-16 起没有「常驻」，第 56 条）
export type Computer = {
  // 同一台电脑挂在 Express 与 MR.ERP 两条连接上合成一行时它连着的几种（第二阶段 4.10）；旧服务端没有
  adapters?: string[];
  adapter: string;
  device: string;
  online: boolean;
  version: string;
  folders: string[];
  update_blocked?: { version: string; at: string } | null;
  id?: string;
  connection?: string;
  can_remove?: boolean;
  // 最近登录 CC 的人、最后报到（UTC ISO）：同名几台时名下带出，分得清（12-16）；旧服务端没有
  user?: string;
  last_seen?: string;
  // 经哪台电脑连上来：云端 Express 的那台是 { kind: "cloud", via, host }，本地的没有（12-16 名下分本地 / 云端）
  link?: { kind: string; via?: string; host?: string } | null;
};

/** 「Windows 拦截了 v1.5.2 的自动更新」；带时刻时接上「· 昨天 18:18」（按这台设备的时区，同对话里的时间）。 */
export function blockedLine(version: string, at?: string): string {
  const text = st.update.blocked.replace("{ver}", version);
  const when = momentText(at);
  return when ? `${text} · ${when}` : text;
}

/** 「昨天 18:18」：按这台设备的时区（同对话里的时间）；没有或解析不了回空串。 */
function momentText(at?: string): string {
  const when = at ? new Date(at) : null;
  if (!when || Number.isNaN(when.getTime())) return "";
  return `${dayLabel(when)} ${new Intl.DateTimeFormat(lang, { hour: "2-digit", minute: "2-digit" }).format(when)}`;
}

/** 电脑名下那一行：连的是哪种；同名的几台（同一台电脑的不同 Windows 用户、换过设备密钥）再接最近登录 CC 的人与最后报到，只放值。 */
export function computerCaption(row: Computer, twin: boolean): string {
  // 云端 Express 写经哪台电脑连上来（第二阶段）；同一台电脑挂在 Express 与 MR.ERP 两条连接上合成一行时两种都写
  const kinds = row.link?.kind === "cloud"
    ? [co.cloudExpress, ...(row.link.via ? [st.through(row.link.via)] : [])]
    : (row.adapters?.length ? row.adapters : [row.adapter]).map((name) => (name === "mrerp" ? "MR.ERP" : t("localExpress")));
  return [...kinds, ...(twin ? [row.user ?? "", momentText(row.last_seen)] : [])].filter(Boolean).join(" · ");
}

async function getJson<T>(method: string): Promise<T | null> {
  const res = await siteFetch(`/api/method/${method}`, { cache: "no-store" }).catch(withReport(() => null, "settings"));
  if (!res?.ok) return null;
  return ((await res.json()) as { message: T }).message;
}

function WebConnections() {
  return (
    <>
      <MrerpRow />
      <PoolComputers />
    </>
  );
}

// 「全所可用」名单能勾的人：与服务端 `set_members` 核新加的人同一口径（启用、有录入 / 推送记录 / 管理角色），
// 只给管理员（`connections.api.member_choices`；第 6 批审查第 6 条：不再借团队成员接口）
const MEMBER_CHOICES = "pearnly_cowork.connections.api.member_choices";

const REMOVE_COMPUTER = "pearnly_cowork.companion.api.remove_device";

/** 池里的电脑（一台一行，服务端 `folder_intake.rules.computers`）：在不在线、自动更新被拦；登记人或管理员「···」移除
 *  （`companion.api.remove_device`：吊销它的密钥、让它退役；它读的定时任务留着、标「电脑已移除」）。下面是管理员的「全所可用」。
 *  inDesktop：CC 桌面版「此电脑 → 连接」下面那一节（带「电脑」标题）；一台电脑都没有时整节不出现，不在桌面版里请人下载桌面版
 *  （第 6 批审查第 7 条）。浏览器的「连接」照旧写「暂无已连接的电脑」+「下载 CC 桌面版」。 */
export function PoolComputers({ inDesktop = false }: { inDesktop?: boolean }) {
  const [rows, setRows] = useState<Computer[] | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  // 电脑列表的接口按产品声明（connect.computers：Cowork 是 folder_intake.api.computers，ERP 是 masters.cc_companies.computers）
  const computers = useProjects((s) => s.connect.computers ?? "");
  const logs = useComputerLogs();
  const load = useCallback(() => void (computers ? getJson<Computer[]>(computers).then((r) => setRows(r ?? [])) : setRows([])), [computers]);
  useEffect(() => {
    load();
    const timer = setInterval(load, 10000);
    return () => clearInterval(timer);
  }, [load]);
  // 移除接口也按产品声明（ERP 是 masters.cc_companies.remove_computer）；没声明的是 Cowork 的
  const removeApi = useProjects((s) => s.connect.remove_computer ?? REMOVE_COMPUTER);
  const remove = async (row: Computer) => {
    if (!row.id) return;
    setBusy(row.id);
    setError("");
    try {
      await postMethod(removeApi, { device: row.id });
      setRows((before) => (before ?? []).filter((item) => item.id !== row.id));
      load();
    } catch (e) { reportCaught(e, "settings");
      setError(shownError(e));
    } finally {
      setBusy("");
    }
  };
  if (!rows) return null;
  if (inDesktop && !rows.length) return <AllMembers heading />;
  return (
    <>
      {inDesktop && (
        <div className="mt-(--cc-settings-section-pt)">
          <Heading>{st.computers}</Heading>
        </div>
      )}
      {!rows.length ? (
        <Row label={<span className="text-muted-foreground">{st.noComputer}</span>}>
          <button
            type="button"
            className="cc-btn"
            onClick={() =>
              void getJson<{ url?: string }>("pearnly_core.cc_desktop.api.installer").then(
                (info) => info?.url && window.open(info.url, "_blank", "noopener,noreferrer"),
              )
            }
          >
            {st.download}
          </button>
        </Row>
      ) : (
        rows.map((row, i) => (
          <ComputerRow
            key={`${row.adapter}-${row.id ?? row.device}-${i}`}
            row={row}
            twin={rows.some((other) => other.device === row.device && (other.id ?? other.device) !== (row.id ?? row.device))}
            busy={!!row.id && busy === row.id}
            onRemove={row.can_remove && row.id ? () => void remove(row) : undefined}
            onLogs={logs.enabled && row.id ? (hours) => void logs.start(row, hours) : undefined}
            logs={row.id ? logs.states[logsKey(row)] : undefined}
            logsHref={logs.download}
          />
        ))
      )}
      {error && <p role="alert" className="mt-(--cc-space-12) text-danger text-body">{error}</p>}
      <AllMembers />
    </>
  );
}

/** 一台电脑：名字、ERP、在不在线；自动更新被 Windows 拦下时多一句（版本 + 时刻）。文件夹按公司在主档页看，这里不列。
 *  能移除时行尾「···」→「移除」（同侧栏行菜单，不另加确认）。一台一行（.cc-settings-row），行间只有细线、不另加空。
 *  管理员另有「···」→「取日志 ›」（`computer-logs`，NLT #9），取好后行内出「下载日志」。 */
export function ComputerRow({ row, onRemove, onLogs, logs, logsHref, busy = false, twin = false }: {
  row: Computer; onRemove?: () => void; onLogs?: (hours: number) => void; logs?: LogState;
  logsHref?: (request: string) => string; busy?: boolean; twin?: boolean;
}) {
  const status = row.online ? "online" : "offline";
  return (
    <div data-marquee-host="" className="cc-settings-row">
      <div className="min-w-0 flex-1">
        <Marquee as="div" className="truncate text-body">{row.device}</Marquee>
        <Marquee as="div" className="truncate text-muted-foreground text-caption" data-slot="cc-computer-caption">
          {computerCaption(row, twin)}
        </Marquee>
        {row.update_blocked && (
          <div className="text-muted-foreground text-caption">{blockedLine(row.update_blocked.version, row.update_blocked.at)}</div>
        )}
        {logsHref && <LogsLine state={logs} href={logsHref} />}
      </div>
      <span className="cc-status-line text-body" data-status={status}>
        <span className="cc-status-dot" />
        {st.status[status]}
      </span>
      {(onRemove || onLogs) && (
        <DropdownMenu.Root>
          <DropdownMenu.Trigger
            disabled={busy}
            aria-label={t("more")}
            className="cc-row-btn cc-tap"
          >
            <MoreHorizontalIcon />
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            {/* 同其他菜单（.cc-menu）；盖在设置弹窗（z 71）上面 */}
            <DropdownMenu.Content align="end" sideOffset={menuOffset()} className="cc-menu z-(--cc-z-confirm) min-w-(--cc-menu-w-md)">
              {onLogs && <LogsMenu onPick={onLogs} />}
              {onRemove && (
                <DropdownMenu.Item className="cc-menu-item" data-danger="" onSelect={onRemove}>
                  {st.remove}
                </DropdownMenu.Item>
              )}
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
      )}
    </div>
  );
}

type PoolConnection = { name: string; adapter: string; main?: boolean; manageable?: boolean; all_members?: boolean; users?: string[] };
type TeamMember = { email: string; display?: string; enabled?: boolean };

/** 「全所可用」（D2，ADR-021 第 31 条）：Express 主连接、只给管理员。打开 = 本所每个有录入权限的人都能用这个池（在自己的电脑上
 *  登录 CC 就加入）；关掉以后只有名单上的人能用，名单在下面逐人开关（`connections.api.set_members`，只改这两项、不升版本）。
 *  名单不能空：只剩一个人时那一个的开关不能关。MR.ERP 没有全所可用，不显示。 */
function AllMembers({ heading = false }: { heading?: boolean }) {
  const [pool, setPool] = useState<PoolConnection | null>(null);
  const [team, setTeam] = useState<TeamMember[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    void getJson<PoolConnection[]>("pearnly_cowork.connections.api.records?limit=100").then((rows) =>
      setPool((rows ?? []).find((row) => row.adapter === "express" && row.main && row.manageable) ?? null),
    );
  }, []);
  useEffect(() => {
    if (!pool || pool.all_members) return;
    void getJson<TeamMember[]>(`${MEMBER_CHOICES}?name=${encodeURIComponent(pool.name)}`).then((found) => setTeam(found ?? []));
  }, [pool]);
  if (!pool) return null;
  const users = pool.users ?? [];
  const save = async (values: { all_members?: boolean; users?: string[] }) => {
    setBusy(true);
    setError("");
    try {
      const next = await postMethod<PoolConnection>("pearnly_cowork.connections.api.set_members", {
        name: pool.name,
        ...(values.all_members === undefined ? {} : { all_members: values.all_members ? 1 : 0 }),
        ...(values.users ? { users: JSON.stringify(values.users) } : {}),
      });
      setPool((before) => (before ? { ...before, all_members: next.all_members, users: next.users } : before));
    } catch (e) { reportCaught(e, "settings");
      setError(shownError(e));
    } finally {
      setBusy(false);
    }
  };
  const listed = [...new Set([...team.map((member) => member.email), ...users])];
  const name = (email: string) => team.find((member) => member.email === email)?.display || email;
  return (
    <div className="mt-(--cc-settings-section-pt)">
      {heading && <Heading>{st.computers}</Heading>}
      <Row label={st.allMembers}>
        <Switch checked={!!pool.all_members} disabled={busy} label={st.allMembers} onChange={(on) => void save({ all_members: on })} />
      </Row>
      {!pool.all_members && (
        <>
          <Heading>{st.members}</Heading>
          {listed.map((email) => {
            const on = users.includes(email);
            return (
              <Row key={email} label={<Marquee className="block truncate">{name(email)}</Marquee>}>
                <Switch
                  checked={on}
                  disabled={busy || (on && users.length === 1)}
                  label={name(email)}
                  onChange={(next) => void save({ users: next ? [...users, email] : users.filter((user) => user !== email) })}
                />
              </Row>
            );
          })}
        </>
      )}
      {error && <p role="alert" className="mt-(--cc-space-12) text-danger text-body">{error}</p>}
    </div>
  );
}

// ── 此电脑：系统 ──

function System({ api }: { api: Desktop }) {
  const { state, refresh } = useDesktopState(api);
  const { error, run } = useAction(api, refresh);
  if (!state) return null;
  return (
    <>
      <Row label={st.autostart}>
        <Switch checked={state.autostart} label={st.autostart} onChange={(on) => void run("autostart", "autostart", { enabled: on })} />
      </Row>
      {/* 方法名写成字面量：契约检查（tests/test_companion_contract.py）按 run("…", "方法") 核对桥里有没有 */}
      <KeepAwakeRows
        state={state}
        onChange={(method, on) =>
          void (method === "keep_awake"
            ? run("keep_awake", "keep_awake", { enabled: on })
            : run("keep_awake_on_battery", "keep_awake_on_battery", { enabled: on }))
        }
      />
      <Row label={st.quickAsk}>
        {state.hotkey ? (
          <Shortcut keys="Ctrl + Alt + Space" kbd />
        ) : (
          <span className="text-muted-foreground text-body">{st.hotkeyBusy}</span>
        )}
      </Row>
      <VersionRow
        version={state.version}
        update={state.update}
        onUpdate={() => void run("update", "update")}
        onDownload={() => void run("download", "download_update")}
      />
      <Row label={st.logs}>
        <button type="button" className="cc-icon-btn" aria-label={st.logs} onClick={() => void run("logs", "logs")}>
          <FolderIcon />
        </button>
      </Row>
      {error && <p className="mt-(--cc-space-12) text-danger text-body">{error}</p>}
    </>
  );
}

/** 「CC 开着时保持电脑唤醒」「用电池时也保持」（同 Claude 桌面版，用户 10-16；companion keep_awake.py，前者默认开、后者 10-18 起默认关）。只在「此电脑 → 系统」
 *  （有桥才有），旧版桌面端的状态里没有这两项就不显示。 */
export function KeepAwakeRows({
  state,
  onChange,
}: {
  state: Pick<DesktopState, "keep_awake" | "keep_awake_on_battery">;
  onChange: (method: "keep_awake" | "keep_awake_on_battery", on: boolean) => void;
}) {
  if (state.keep_awake === undefined) return null;
  return (
    <>
      <Row label={st.keepAwake}>
        <Switch checked={state.keep_awake} label={st.keepAwake} onChange={(on) => onChange("keep_awake", on)} />
      </Row>
      <Row label={st.keepAwakeOnBattery}>
        <Switch
          checked={state.keep_awake_on_battery ?? false}
          label={st.keepAwakeOnBattery}
          onChange={(on) => onChange("keep_awake_on_battery", on)}
        />
      </Row>
    </>
  );
}

/**
 * 「版本」一行：本机版本 + 更新的真实状态（companion auto_update.state）。自动更新被 Windows 拦下（blocked）时一句话 +
 * 「下载新版」（桌面端在系统浏览器打开官网下载，不再重试安装）；其余照旧「检查更新 / 立即更新」。
 */
export function VersionRow({
  version,
  update,
  onUpdate,
  onDownload,
}: {
  version: string;
  update: { state: string; version: string };
  onUpdate: () => void;
  onDownload: () => void;
}) {
  const { state: updateState, version: next } = update;
  const blocked = updateState === "blocked";
  const waiting = ["found", "ready", "failed"].includes(updateState);
  const working = ["checking", "downloading", "installing"].includes(updateState);
  const updateText = blocked
    ? blockedLine(next)
    : updateState in st.update
      ? st.update[updateState as keyof typeof st.update].replace("{ver}", next)
      : "";
  return (
    <Row
      label={
        <span>
          {st.version} <span className="text-muted-foreground">v{version}</span>
        </span>
      }
    >
      {updateText && (
        <span className="flex items-center gap-(--cc-space-4) text-muted-foreground text-body">
          {updateState === "latest" && <CheckIcon className="size-(--cc-settings-close)" />}
          {updateText}
        </span>
      )}
      {blocked ? (
        <button type="button" className="cc-btn" onClick={onDownload}>
          {st.downloadNew}
        </button>
      ) : (
        !working && (
          <button type="button" className="cc-btn" onClick={onUpdate}>
            {waiting ? st.updateNow : st.checkUpdate}
          </button>
        )
      )}
    </Row>
  );
}
