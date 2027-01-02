// 「云端 Express」（第二阶段，用户 11-24 审定草图 express-cloud-连接页草图.html）：CC 桌面版「设置 → 连接 → 账本」里第三行。
//
//   CloudExpressRow     — 「云端 Express」，名下小字是云端主机名；右边「● 状态 + ···」（还没连过时是「连接」）。点行展开：云端那份
//                         CC 报上来的数据文件夹（一行一个，下面小字账套数）+「重新查找」「添加文件夹…」——同本地 Express 展开后的样子，
//                         区别只在「添加文件夹」是弹窗里手填云端主机上的路径（这台电脑选不到那里的文件夹）。「···」：重新登录、实操登录、
//                         云端安装命令（自动安装做好前的兜底）、主机 · 账号与云端 CC 版本（只读两行）、断开。
//   CloudExpressConnect — 连接弹窗，同 MR.ERP 一样一个弹窗里填地址、用户名、密码，点一次「连接」，正在连接 / 已连接 / 失败原因都写在弹窗里；
//                         输过一次就记住（桥存本机凭据管理器），以后开机自动连。桌面版没有 connect_dialog（旧版）时不出密码框，
//                         桥照旧弹原生小窗收。
//                         「实操登录」（界面术语同左上角「实操」；内部仍叫代录）两格也在这个弹窗里（11-28 用户：一个弹窗一次输完）：云端那本
//                         Express 的用户名、密码，可空着，只存这台电脑（桥本机凭据管理器）；以后补填点「重新登录」开同一个弹窗。
//   CloudAddPlace       — 「添加文件夹…」：手填云端主机上的路径，云端那份 CC 去核（在不在、是不是 Express），结果写在弹窗里。
//   CloudPairing        — 云端安装命令块（兜底）：桥 cloud_pair_begin 回的一行命令、复制、剩余时间；过期「重新生成」；配好收起。
// 密码只经本机桥交出，不存页面状态以外的地方、不进地址栏、不发服务端；关弹窗即丢。

import { ChevronRightIcon, CloudIcon, FolderIcon, MoreHorizontalIcon, XIcon } from "lucide-react";
import { type FC, useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  CodeBlock, CodeBlockActions, CodeBlockContent, CodeBlockCopyButton, CodeBlockFooter,
} from "@/components/ui/code-block";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Marquee } from "@/components/ui/marquee";
import { Spinner } from "@/components/ui/spinner";
import { op, st, t } from "@/i18n";
import { type Desktop, useDesktopFeatures } from "@/lib/desktop";
import { cloudOperator } from "@/lib/frappe";
import { cn } from "@/lib/utils";

export type CloudState = "idle" | "connecting" | "connected" | "login_failed" | "replaced";
export type CloudPlace = { path: string; ledgers: number };
/** 云端那份 CC 回的「添加文件夹」弹窗那一层目录（12-17）：``ledgers`` 是数据根登记的账套数，不是数据根为 null */
export type CloudEntry = { name: string; path: string; ledgers: number | null };
export type CloudBrowse = { id: string; code: string; path: string; entries: CloudEntry[] };
export type CloudSummary = {
  version: string; members: string; scan: string; scannedAt: number; add: { id?: string; code?: string }; browse: CloudBrowse | null;
};
export type CloudStatus = {
  state: CloudState;
  link: { host: string; port: number; user: string; name?: string } | null;
  places: CloudPlace[];
  remembered: boolean;
  reason: string;
  cloud: CloudSummary | null;
  /** 桥有「删除连接」（cloud_forget）：「断开连接」只断开、留着已存密码，删连接与密码是这一项（11-28 用户定） */
  forget: boolean;
  /** 桥正在替人装云端 CC（段 ③ a）：页面不自己生成安装命令（会让桥的令牌作废） */
  installing: boolean;
  /** 桥上存着实操登录（云端 Express 账号）：弹窗里那两格显示圆点 */
  operatorRemembered: boolean;
  /** 桥替人装云端 CC 走到哪一步（preparing / installing / pairing / finding）；空 = 不在装 */
  step: string;
  /** 桥起过安装连接却没拿到配对回执（服务商不放行连接时启动程序等）：显示需服务商处理 */
  installBlocked: boolean;
  installLogoff: boolean;
  /** 点过「移除」而云端上装的东西没删成（没回执 / 没连着）：连接留着，照实写没移除 */
  removeFailed: boolean;
  /** 远程桌面连着，但云端那份 CC 超过在线时限没有动静（停了 / 不在这个会话里）：不写已连接 */
  silent: boolean;
};

const DEFAULT_PORT = 3389;

/** 桥的 cloud_status 回包 → 这一行要的状态；旧版桥（没有这个动作）回 null，不出这一行。 */
export function cloudStatus(raw: unknown): CloudStatus | null {
  const value = (raw ?? {}) as {
    ok?: boolean; state?: string; link?: CloudStatus["link"]; places?: unknown; remembered?: unknown; reason?: unknown;
    cloud?: Partial<CloudSummary> | null; forget?: unknown; installing?: unknown; install_blocked?: unknown; install_logoff?: unknown;
    operator_remembered?: unknown; step?: unknown; silent?: unknown; remove_failed?: unknown;
  };
  if (!value.ok) return null;
  const states: CloudState[] = ["idle", "connecting", "connected", "login_failed", "replaced"];
  const places = (Array.isArray(value.places) ? value.places : [])
    .map((item) => (typeof item === "string" ? { path: item, ledgers: -1 } : (item as CloudPlace)))
    .filter((item): item is CloudPlace => !!item && typeof item.path === "string" && !!item.path);
  const cloud = value.cloud && typeof value.cloud === "object"
    ? { version: String(value.cloud.version ?? ""), members: String(value.cloud.members ?? ""), scan: String(value.cloud.scan ?? ""),
        scannedAt: Number((value.cloud as { scanned_at?: unknown }).scanned_at ?? 0) || 0,
        add: value.cloud.add && typeof value.cloud.add === "object" ? value.cloud.add : {},
        browse: browseOf((value.cloud as { browse?: unknown }).browse) }
    : null;
  return {
    state: states.includes(value.state as CloudState) ? (value.state as CloudState) : "idle",
    link: value.link && typeof value.link.host === "string" ? value.link : null,
    places, remembered: value.remembered === true, reason: typeof value.reason === "string" ? value.reason : "", cloud,
    forget: value.forget === true,
    installing: value.installing === true,
    operatorRemembered: value.operator_remembered === true,
    step: typeof value.step === "string" ? value.step : "",
    installBlocked: value.install_blocked === true,
    installLogoff: value.install_logoff === true,
    removeFailed: value.remove_failed === true,
    silent: value.silent === true,
  };
}

function browseOf(raw: unknown): CloudBrowse | null {
  const value = (raw ?? {}) as { id?: unknown; code?: unknown; path?: unknown; entries?: unknown };
  if (typeof value.id !== "string" || !value.id) return null;
  const entries = (Array.isArray(value.entries) ? value.entries : [])
    .filter((item): item is CloudEntry => !!item && typeof item.path === "string" && !!item.path && typeof item.name === "string")
    .map((item) => ({ name: item.name, path: item.path, ledgers: typeof item.ledgers === "number" ? item.ledgers : null }));
  return { id: value.id, code: String(value.code ?? ""), path: String(value.path ?? ""), entries };
}

/** 云端主机上的两个路径是不是同一个（Windows：不分大小写、不计末尾的 \）。 */
export const samePath = (a: string, b: string) =>
  a.replace(/[\\/]+$/, "").toLowerCase() === b.replace(/[\\/]+$/, "").toLowerCase();

/** 上一层（「D:\\X\\Y」→「D:\\X」，「D:\\X」→「D:\\」，盘符 → 空 = 列盘符）。 */
export function parentPath(path: string): string {
  const text = path.replace(/[\\/]+$/, "");
  const cut = text.lastIndexOf("\\");
  if (cut < 0) return "";
  return cut === 2 && text[1] === ":" ? text.slice(0, 3) : text.slice(0, cut);
}

/** 面包屑：「D:\\X\\Y」→ [D:\\, D:\\X, D:\\X\\Y]。 */
export function crumbsOf(path: string): { name: string; path: string }[] {
  const parts = path.replace(/[\\/]+$/, "").split("\\").filter(Boolean);
  return parts.map((name, index) => {
    const joined = parts.slice(0, index + 1).join("\\");
    return { name, path: index === 0 ? `${joined}\\` : joined };
  });
}

/** 状态行：字 + 圆点颜色（同电脑列表的 cc-status-line）。登录失败写桥给的同一个原因（同连接弹窗，``loginReason``）。 */
export function cloudStatusLine(state: CloudState, reason = "", installLogoff = false, silent = false): { text: string; tone: string } {
  if (state === "connecting") return { text: st.status.connecting, tone: "connecting" };
  // 云端那份 CC 没动静：单据没人领，照电脑列表里离线的电脑写
  if (state === "connected" && silent) return { text: st.status.offline, tone: "offline" };
  if (state === "connected") return { text: st.status.online, tone: "online" };
  if (state === "login_failed") return { text: loginReason(reason), tone: "attention" };
  // 挂着「需先注销云端登录」时被挤：多半是人按提示用服务商登录程序进去注销，挤下了 CC 的连接——仍写需先注销（12-18 主会话），
  // 不写成「账号已在别处登录」；「重新连接」照旧先弹挤掉确认（人可能还没注销完）
  if (state === "replaced") return { text: installLogoff ? st.cloudStep.logoff : op.reason.account_in_use, tone: "attention" };
  return { text: st.notConnected, tone: "offline" };
}

/** 登录失败的原因（桥的 reason）：账号或密码不对 / 密码过期 / 账号不可用；认不出（主机一直没回应等，没碰到 Express 账号）写「连接失败」。 */
export const loginReason = (reason: string) =>
  (st.loginReason as Record<string, string>)[reason] ?? st.linkFailed;

/** 「添加文件夹」的结果（云端 CC 回的 code）→ 弹窗里一行；ok 回空串。 */
export const addPlaceFailure = (code: string) =>
  code === "ok" ? "" : code === "not_found" ? st.expressNotFound : st.pathNotUsable;

/** 地址框：主机，端口不是 3389 时写成「主机:端口」。 */
export const addressOf = (host: string, port?: number) => (host && port && port !== DEFAULT_PORT ? `${host}:${port}` : host);

/** 「主机:端口」拆开；没写端口回 ""（桥按 3389）。 */
export function splitAddress(value: string): { host: string; port: number | "" } {
  const text = value.trim();
  const found = /^([^:\s]+):(\d{1,5})$/.exec(text);
  return found ? { host: found[1], port: Number(found[2]) } : { host: text, port: "" };
}

/** 配对块的几种样子：准备中 / 命令就绪 / 已过期（到时或被拒，令牌已作废）/ 准备失败（桥的 code）。 */
export type Pair =
  | { phase: "preparing" }
  | { phase: "ready"; command: string; expires: number }
  | { phase: "expired" }
  | { phase: "failed"; code: string };

/** 桥的 cloud_pair_begin 回包 → 配对块；令牌只随命令走，不单独留。 */
export function pairOutcome(raw: unknown): Pair {
  const value = (raw ?? {}) as { ok?: boolean; command?: unknown; expires?: unknown; code?: unknown };
  if (value.ok && typeof value.command === "string" && value.command && typeof value.expires === "number") {
    return { phase: "ready", command: value.command, expires: value.expires };
  }
  return { phase: "failed", code: typeof value.code === "string" ? value.code : "" };
}

/** 准备失败的一行：宿主没起 = 未连接；no_package / download_failed / checksum / write_failed（及其他）= 安装文件备不好。 */
export const pairFailure = (code: string) => (code === "not_running" ? st.notConnected : st.cloudPackageFailed);

/** 剩余秒数（expires 是墙上时钟秒，同一台电脑）。 */
export const secondsLeft = (expires: number, now: number) => Math.max(0, Math.ceil(expires - now / 1000));

/** 「1:05」。 */
export const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

/** 跟着桥的 cloud_status：挂上取一次、桥说变了再取；重取回这一次拿到的状态。先问的后到就不用，不让旧状态盖掉新的。 */
export function useCloudStatus(api: Desktop): [CloudStatus | null, () => Promise<CloudStatus | null>] {
  const [status, setStatus] = useState<CloudStatus | null>(null);
  const asked = useRef(0);
  const shown = useRef(0);
  const reload = useCallback(async () => {
    const turn = ++asked.current;
    const found = cloudStatus(await api.call("cloud_status"));
    if (turn > shown.current) {
      shown.current = turn;
      setStatus(found);
    }
    return found;
  }, [api]);
  useEffect(() => {
    void reload();
    return api.onChanged(() => void reload());
  }, [api, reload]);
  return [status, reload];
}

// map: cloud-express
/** 设置 → 连接 → 账本里的「云端 Express」一行（只在 CC 桌面版里）。 */
export const CloudExpressRow: FC<{ api: Desktop }> = ({ api }) => {
  const [status, reload] = useCloudStatus(api);
  const [dialog, setDialog] = useState<"" | "connect" | "place">("");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  // 配对块：null = 不显示；数字变了 = 重新挂一块（重新生成命令）
  const [pairing, setPairing] = useState<number | null>(null);
  // 被挤时点「重新连接」先确认
  const [confirming, setConfirming] = useState(false);
  if (!status) return null;
  const { link, state, places, cloud } = status;
  // 云端那份 CC 报过状态：浏览、移除文件夹才发得出去（没报过时桥回 not_ready）
  const silent = state === "connected" && status.silent;
  const ready = state === "connected" && !!cloud && !silent;
  const line = cloudStatusLine(state, status.reason, status.installLogoff, silent);
  // 桥替人装云端 CC 时在做哪一步（11-28 用户：等待时要知道在做什么）：只用官方 Spinner + 一行字
  const step = status.step ? (st.cloudStep as Record<string, string>)[status.step] ?? "" : "";
  const pair = () => setPairing((n) => (n ?? 0) + 1);
  const finish = (pending: Promise<unknown>) => {
    setBusy(true);
    void pending.then(() => {
      setBusy(false);
      reload();
    });
  };
  // 断开只断开：连接与已存密码留着，「重新登录」免输（11-28 用户定）
  const disconnect = () => {
    setPairing(null);
    finish(api.call("cloud_disconnect"));
  };
  // 「移除」：删连接、远程桌面密码与实操登录
  const forget = () => {
    setPairing(null);
    finish(api.call("cloud_forget"));
  };
  const rescan = () => void api.call("cloud_rescan").then(reload);
  // 「重新连接」（11-30 用户）：用存着的连接与密码直接连；没存密码时弹连接弹窗。被挤时先确认（会断开别处正在用的登录）
  const reconnect = () => {
    if (!link) return;
    setBusy(true);
    void api.call("cloud_connect", { host: link.host, port: link.port, user: link.user, inline: true }).then((result) => {
      setBusy(false);
      if (result?.code === "password_required") setDialog("connect");
      reload();
    });
  };
  // 「云端没移除」那句叫人重新连接：还连着时也给这个按钮（D-231）
  const offerReconnect = link && (state === "replaced" || state === "idle" || silent || (state === "connected" && status.removeFailed)) && !status.step && !status.installing;
  return (
    <>
      {/* 同本地 Express 一行（第二车 12-16 / 12-17 排版）：点行开合看云端报上来的数据文件夹（向右缩进一档）；行上的按钮进
          .cc-settings-actions（窄屏换到行名下一行）；「···」重新登录 / 安装命令 / 断开 / 移除 */}
      <Collapsible open={open && !!link} onOpenChange={setOpen}>
      <div data-marquee-host="" className="cc-settings-row" data-slot="cc-cloud-express-row">
        <CollapsibleTrigger disabled={!link} aria-label={st.cloudExpress} data-slot="cc-cloud-express-toggle"
          className="cc-tap flex min-w-0 flex-1 items-center gap-(--cc-space-12) text-start">
          <Caret hidden={!link} />
          <CloudIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
          <span className="min-w-0 flex-1">
            <Marquee as="span" className="block truncate text-body">{st.cloudExpress}</Marquee>
            {/* 名下：状态 · 主机（同本地那行「状态 · 站点」）；进行中 / 待处理的状态也写在这里（11-30 用户：写在这一行自己名下） */}
            {link && !step && (
              <span className="flex min-w-0 items-center gap-(--cc-space-6) text-caption" data-slot="cc-cloud-express-host">
                <span className="cc-status-line" data-status={line.tone} data-slot="cc-cloud-express-status">
                  <span className="cc-status-dot" />
                  {line.text}
                </span>
                <Marquee as="span" className="min-w-0 truncate text-muted-foreground">{`· ${link.name || link.host}`}</Marquee>
              </span>
            )}
            {link && step && (
              <span className="flex items-center gap-(--cc-space-6) text-muted-foreground text-caption" data-slot="cc-cloud-express-step">
                <Spinner />
                <Marquee as="span" className="min-w-0 truncate">{step}</Marquee>
              </span>
            )}
            {link && !step && !cloud && (state === "connected" || state === "idle") && (status.installLogoff || status.installBlocked) && (
              <span
                className="cc-status-line text-caption"
                data-wrap=""
                data-status="attention"
                data-slot={status.installLogoff ? "cc-cloud-express-logoff" : "cc-cloud-express-blocked"}
              >
                {status.installLogoff ? st.cloudStep.logoff : st.cloudStep.provider}
              </span>
            )}
            {link && !step && status.removeFailed && (
              <span className="cc-status-line text-caption" data-wrap="" data-status="attention" data-slot="cc-cloud-express-unremoved">
                {st.cloudStep.unremoved}
              </span>
            )}
          </span>
        </CollapsibleTrigger>
        <div className="cc-settings-actions" data-slot="cc-cloud-express-actions">
          {offerReconnect && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => (state === "replaced" ? setConfirming(true) : reconnect())}
              data-slot="cc-cloud-express-reconnect"
            >
              {st.reconnect}
            </Button>
          )}
          {!link && (
            <Button variant="outline" disabled={busy} onClick={() => setDialog("connect")} data-slot="cc-cloud-express-connect">
              {st.connect}
            </Button>
          )}
          {link && state === "connected" && !silent && (
            <>
              <Button variant="outline" onClick={rescan} data-slot="cc-cloud-express-rescan">
                {st.findAgain}
              </Button>
              <Button variant="outline" onClick={() => setDialog("place")} data-slot="cc-cloud-express-add-place">
                {st.addFolder}
              </Button>
            </>
          )}
        </div>
        {link && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-sm" disabled={busy} aria-label={t("more")} className="cc-tap">
                <MoreHorizontalIcon />
              </Button>
            </DropdownMenuTrigger>
            {/* 同设置里其他菜单：盖在设置弹窗（z 71）上面 */}
            <DropdownMenuContent align="end" className="z-(--cc-z-confirm) min-w-(--cc-menu-w-md)">
              <DropdownMenuItem onSelect={() => setDialog("connect")} data-slot="cc-cloud-express-relogin">
                {st.relogin}
              </DropdownMenuItem>
              {/* 手动兜底：只在已连接、云端 CC 此刻没在报状态、也不在自动安装时给（装好且在报时不需要） */}
              {state === "connected" && !cloud && !status.installing && (
                <DropdownMenuItem onSelect={pair} data-slot="cc-cloud-express-pair">
                  {st.installCommand}
                </DropdownMenuItem>
              )}
              <DropdownMenuSeparator />
              <DropdownMenuLabel className="font-normal text-muted-foreground text-caption" data-slot="cc-cloud-express-detail">
                {`${link.name || link.host} · ${link.user}`}
                {cloud?.version && <div>{`CC ${cloud.version}`}</div>}
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={disconnect}>
                {/* 旧桌面版（1.12.49 及以前，回包不带 forget）的断开连同连接与密码一起删：如实写「移除」 */}
                {status.forget ? st.disconnect : st.remove}
              </DropdownMenuItem>
              {status.forget && (
                <DropdownMenuItem variant="destructive" onSelect={forget} data-slot="cc-cloud-express-forget">
                  {st.remove}
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {/* 展开：云端那份 CC 报上来的数据文件夹（小字账套数），同本地文件夹行向右缩进一档 */}
      <CollapsibleContent data-slot="cc-cloud-express-places">
        {places.map((place) => (
          <div data-marquee-host="" key={place.path} className="cc-settings-row ps-(--cc-settings-indent) text-body"
            data-slot="cc-cloud-express-place">
            <FolderIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
            <div className="min-w-0 flex-1">
              <Marquee as="div" className="truncate" title={place.path}>
                {place.path}
              </Marquee>
              {place.ledgers >= 0 && <div className="text-muted-foreground text-caption">{st.ledgerCount(place.ledgers)}</div>}
            </div>
            {/* 同本地 Express 文件夹行（12-17 用户）：移除后「添加文件夹」弹窗里它回到可选；只剩一个时不能移除 */}
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={st.remove}
              title={st.remove}
              disabled={!ready || busy || places.length <= 1}
              onClick={() => finish(api.call("cloud_remove_place", { path: place.path }))}
              className="cc-tap"
              data-slot="cc-cloud-express-remove-place"
            >
              <XIcon />
            </Button>
          </div>
        ))}
        {!places.length && cloud?.members === "no_books" && (
          <p className="ps-(--cc-settings-indent) py-(--cc-space-12) text-muted-foreground text-body">{st.expressNotFound}</p>
        )}
      </CollapsibleContent>
      </Collapsible>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent size="sm" data-slot="cc-cloud-express-reconnect-confirm">
          <AlertDialogHeader>
            <AlertDialogTitle>{st.reconnectConfirm}</AlertDialogTitle>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={reconnect}>{st.reconnect}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      {pairing !== null && <CloudPairing key={pairing} api={api} onDone={() => setPairing(null)} />}
      {dialog === "connect" && (
        <CloudExpressConnect
          api={api}
          onClose={(connected) => {
            setDialog("");
            // 旧桌面版（没有自动安装，cloud_status 不带 forget）：云端那份 CC 还没报过状态就给出安装命令。新桌面版由桥自己装
            // （连接时启动程序，不发键），安装命令只留在「···」里给看得到云端桌面的人手动用（11-30 主会话）
            if (connected && !cloud && !status.installing && !status.forget) pair();
            reload();
          }}
        />
      )}
      {dialog === "place" && <CloudAddPlace api={api} onClose={() => { setDialog(""); reload(); }} />}
    </>
  );
};

/** 行下面的配对块：挂上即调 cloud_pair_begin；只有命令、复制、剩余时间，过期后「重新生成」。 */
export const CloudPairing: FC<{ api: Desktop; onDone: () => void }> = ({ api, onDone }) => {
  const [pair, setPair] = useState<Pair>({ phase: "preparing" });
  const [now, setNow] = useState(() => Date.now());
  const alive = useRef(true);
  const done = useRef(onDone);
  done.current = onDone;
  const begin = useCallback(() => {
    setPair({ phase: "preparing" });
    void api.call("cloud_pair_begin").then((raw) => {
      if (!alive.current) return;
      setNow(Date.now());
      setPair(pairOutcome(raw));
    });
  }, [api]);
  useEffect(() => {
    alive.current = true;
    begin();
    return () => {
      alive.current = false;
    };
  }, [begin]);
  // 配对有进展时桥发 changed：配好了收起；被拒（令牌已作废）按过期
  useEffect(
    () =>
      api.onChanged(() => {
        void api.call("cloud_pair_status").then((raw) => {
          const found = raw as unknown as { ok?: boolean; state?: string };
          if (!alive.current || !found.ok) return;
          if (found.state === "paired") done.current();
          else if (found.state === "failed") setPair((p) => (p.phase === "ready" ? { phase: "expired" } : p));
        });
      }),
    [api],
  );
  const left = pair.phase === "ready" ? secondsLeft(pair.expires, now) : 0;
  // 倒计时：只在命令就绪时每秒走一次，到 0 丢掉命令
  useEffect(() => {
    if (pair.phase !== "ready") return;
    if (left === 0) return setPair({ phase: "expired" });
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [pair.phase, left]);
  return (
    <div className="cc-cloud-pair" data-slot="cc-cloud-express-pairing" data-phase={pair.phase}>
      {pair.phase === "preparing" && <Spinner />}
      {pair.phase === "failed" && (
        <div className="cc-cloud-pair-line">
          <span role="alert" className="min-w-0 flex-1 text-danger text-body" data-slot="cc-cloud-express-pair-error">
            {pairFailure(pair.code)}
          </span>
          <Button variant="outline" onClick={begin} data-slot="cc-cloud-express-retry">
            {st.retry}
          </Button>
        </div>
      )}
      {pair.phase === "expired" && (
        <div className="cc-cloud-pair-line">
          <span className="min-w-0 flex-1 text-muted-foreground text-body" data-slot="cc-cloud-express-expired">
            {st.expired}
          </span>
          <Button variant="outline" onClick={begin} data-slot="cc-cloud-express-regenerate">
            {st.regenerate}
          </Button>
        </div>
      )}
      {pair.phase === "ready" && (
        <CodeBlock size="sm">
          <CodeBlockContent wrap className="select-all">
            {pair.command}
          </CodeBlockContent>
          <CodeBlockFooter>
            <span className="cc-cloud-pair-left" data-slot="cc-cloud-express-left">
              {clock(left)}
            </span>
            <CodeBlockActions>
              <CodeBlockCopyButton value={pair.command} />
            </CodeBlockActions>
          </CodeBlockFooter>
        </CodeBlock>
      )}
    </div>
  );
};

/** 连接弹窗：地址、用户名由桥预填（已存的连接，或本机 TSplus 的 Session.rdp），密码在这里填；新桌面版（connect_dialog）一个弹窗点一次
 *  「连接」，结果写在弹窗里；记住了的密码不用再填（桥用存的）。旧桌面版不出密码框，桥弹原生小窗收。 */
export const CloudExpressConnect: FC<{ api: Desktop; onClose: (connected: boolean) => void }> = ({ api, onClose }) => {
  const inline = !!useDesktopFeatures().connectDialog;
  // Express 登录两格只给云端代录用：代录不做云端时不出（12-28 用户），桥上已存的登录不动
  const operator = inline && cloudOperator();
  // 新桌面版（cloud_prefill 带 program，12-17 用户）：地址不手填，选服务商登录程序，地址 / 端口 / 域读它留下的 Session.rdp；
  // 旧桌面版没有这一项，照旧手填地址
  const [byProgram, setByProgram] = useState(false);
  const [status, reload] = useCloudStatus(api);
  const [address, setAddress] = useState("");
  const [program, setProgram] = useState<{ name: string; rdp: boolean; domain: string }>({ name: "", rdp: false, domain: "" });
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [opUser, setOpUser] = useState("");
  const [opPassword, setOpPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState("");
  // 点「连接」后看到过「正在连接」：之后回到「未连接」（连接窗口被关、连不上）就结束等待
  const went = useRef(false);
  const passwordInput = useRef<HTMLInputElement>(null);
  // 被别处的登录挤下线后再连，会把那个人挤下线：先说一句；这次打开里答应过就不再问（密码填错重来时）。CC 有自己的云端会话，
  // 平常连接不碰会计，第一次点「连接」不说（用户 12-26）
  const [confirming, setConfirming] = useState(false);
  const agreed = useRef(false);
  useEffect(() => {
    let alive = true;
    const load = () =>
      void api.call("cloud_prefill").then((raw) => {
        const found = raw as unknown as {
          ok?: boolean; host?: string; port?: number; user?: string; domain?: string; program?: string; rdp?: boolean;
        };
        if (!alive || !found.ok) return;
        const fromProgram = typeof found.program === "string";
        setByProgram(fromProgram);
        if (fromProgram) {
          // 地址只来自桥（已存的连接或 Session.rdp），选了程序、登录过一次后桥通知变了，这里重取
          setAddress(addressOf(found.host ?? "", found.port));
          setProgram({ name: found.program ?? "", rdp: found.rdp === true, domain: found.domain ?? "" });
        } else {
          // 人已经开始填了就不盖掉
          setAddress((now) => now || addressOf(found.host ?? "", found.port));
        }
        setUser((now) => now || (found.user ?? ""));
      });
    load();
    // 新桌面版：选了登录程序、在服务商程序里登录过一次后桥通知变了（Session.rdp 出现）就重取预填；旧桌面版地址手填，不跟
    let off: (() => void) | undefined;
    void api.call("cloud_prefill").then((raw) => {
      if (alive && typeof (raw as unknown as { program?: unknown }).program === "string") off = api.onChanged(load);
    });
    return () => {
      alive = false;
      off?.();
    };
  }, [api]);
  const pickProgram = () => void api.call("cloud_pick_program");
  // 点了「连接」之后跟着会话：连上就关；登录失败 / 被别处登录挤下就把原因写在弹窗里
  const state = status?.state;
  useEffect(() => {
    if (!waiting || !status) return;
    if (state === "connected") return onClose(true);
    if (state === "connecting") went.current = true;
    if (state === "idle" && went.current) {
      setWaiting(false);
      setError(st.linkFailed);
    }
    if (state === "login_failed") {
      setWaiting(false);
      setPassword("");
      setError(loginReason(status.reason));
    } else if (state === "replaced") {
      setWaiting(false);
      setError(op.reason.account_in_use);
    }
  }, [waiting, state, status, onClose]);
  const submit = async () => {
    setBusy(true);
    setError("");
    went.current = false;
    const { host, port } = splitAddress(address);
    const result = inline
      ? await api.call("cloud_connect", { host, port, user: user.trim(), inline: true, ...(password ? { password } : {}) })
      : await api.call("cloud_connect", { host, port, user: user.trim() });
    if (result.cancelled || !result.ok || !inline) setBusy(false);
    // 原生小窗里点了取消：留在弹窗，不报错
    if (result.cancelled) return;
    // 本机没存密码又没填：光标放到密码框（不另加文案）
    if (result.code === "password_required") return passwordInput.current?.focus();
    if (!result.ok) return setError(st.linkFailed);
    if (!inline) return onClose(true);
    setPassword("");
    // 实操登录两格：都填了才存（空着不报错、不拦，以后点「重新登录」补）
    if (operator && opUser.trim() && opPassword) {
      const saved = await api.call("cloud_operator_authorize", { connection: "default", inline: true, username: opUser.trim(), password: opPassword });
      setOpPassword("");
      // 没存上：留在弹窗让人重填，不等连上就关（远程连接那边照常在连，行上看得到）
      if (!saved.ok && !saved.cancelled) {
        setBusy(false);
        setError(st.mrerpAuthorizeFailed);
        return;
      }
    }
    // 桥回 cloud_connect 之前已经换上新连接：从这时重取的状态起才等结果，不把旧连接的「已连接」当成这次的
    const now = await reload();
    setBusy(false);
    // 人点的连接一起来就是「正在连接」；首次安装先不连，但带着在装的标记。两样都不是 = 没起来，不等
    if (now?.state === "idle" && !now.installing && !now.step) return setError(st.linkFailed);
    setWaiting(true);
  };
  const press = () => (agreed.current || state !== "replaced" ? void submit() : setConfirming(true));
  const agree = () => {
    agreed.current = true;
    void submit();
  };
  const progress = waiting || busy;
  return (
    <>
    <Dialog open onOpenChange={(v) => !v && onClose(false)}>
      <DialogContent
        aria-describedby={undefined}
        data-slot="cc-cloud-express-dialog"
        className="z-(--cc-z-confirm) max-w-(--cc-dialog-w-sm)"
      >
        <DialogHeader>
          <DialogTitle>{st.cloudExpress}</DialogTitle>
        </DialogHeader>
        {/* 上半段远程连接、下半段 Express 登录，两个小标题对称（11-30 用户） */}
        {inline && <div className="text-body" data-slot="cc-cloud-express-remote-title">{st.remoteLink}</div>}
        {byProgram ? (
          <Field>
            <FieldLabel htmlFor="cc-cloud-express-program">{st.loginProgram}</FieldLabel>
            <div className="flex items-center gap-(--cc-space-8)">
              <Input id="cc-cloud-express-program" value={program.name} readOnly className="min-w-0 flex-1"
                data-slot="cc-cloud-express-program" />
              <Button variant="outline" onClick={pickProgram} data-slot="cc-cloud-express-pick-program">
                {program.name ? st.change : st.choose}
              </Button>
            </div>
            {address ? (
              <Marquee as="div" className="truncate text-muted-foreground text-caption" data-slot="cc-cloud-express-target">
                {[address, program.domain].filter(Boolean).join(" · ")}
              </Marquee>
            ) : (
              <span className="cc-status-line text-caption" data-wrap="" data-status="attention" data-slot="cc-cloud-express-no-rdp">
                <span className="cc-status-dot" />
                {st.signInWithProgram}
              </span>
            )}
          </Field>
        ) : (
          <Field>
            <FieldLabel htmlFor="cc-cloud-express-address">{st.address}</FieldLabel>
            <Input
              id="cc-cloud-express-address"
              value={address}
              autoComplete="off"
              onChange={(e) => setAddress(e.target.value)}
              data-slot="cc-cloud-express-address"
            />
          </Field>
        )}
        <Field>
          <FieldLabel htmlFor="cc-cloud-express-user">{st.username}</FieldLabel>
          <Input
            id="cc-cloud-express-user"
            value={user}
            autoComplete="off"
            onChange={(e) => setUser(e.target.value)}
            data-slot="cc-cloud-express-user"
          />
        </Field>
        {inline && (
          <Field>
            <FieldLabel htmlFor="cc-cloud-express-password">{st.password}</FieldLabel>
            <Input
              id="cc-cloud-express-password"
              ref={passwordInput}
              type="password"
              value={password}
              autoComplete="off"
              placeholder={status?.remembered ? "••••••••" : undefined}
              onChange={(e) => setPassword(e.target.value)}
              data-slot="cc-cloud-express-password"
            />
          </Field>
        )}
        {operator && (
          <>
            <div className="text-body" data-slot="cc-cloud-express-operator-title">{op.expressLogin}</div>
            <Field>
              <FieldLabel htmlFor="cc-cloud-operator-user">{st.username}</FieldLabel>
              <Input id="cc-cloud-operator-user" value={opUser} autoComplete="off"
                placeholder={status?.operatorRemembered ? "••••••••" : undefined}
                onChange={(e) => setOpUser(e.target.value)} data-slot="cc-cloud-operator-user" />
            </Field>
            <Field>
              <FieldLabel htmlFor="cc-cloud-operator-password">{st.password}</FieldLabel>
              <Input id="cc-cloud-operator-password" type="password" value={opPassword} autoComplete="off"
                placeholder={status?.operatorRemembered ? "••••••••" : undefined}
                onChange={(e) => setOpPassword(e.target.value)} data-slot="cc-cloud-operator-password" />
            </Field>
          </>
        )}
        <DialogFooter>
          {progress && !error && (
            <span className="me-auto text-muted-foreground text-body" data-slot="cc-cloud-express-progress">
              {st.connecting}
            </span>
          )}
          {error && <span role="alert" className="me-auto text-danger text-body">{error}</span>}
          <Button variant="outline" onClick={() => onClose(false)}>
            {t("cancel")}
          </Button>
          <Button disabled={progress || !address.trim() || !user.trim()} onClick={press}>
            {st.connect}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <AlertDialog open={confirming} onOpenChange={setConfirming}>
      <AlertDialogContent size="sm" data-slot="cc-cloud-express-connect-confirm">
        <AlertDialogHeader>
          <AlertDialogTitle>{st.reconnectConfirm}</AlertDialogTitle>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
          <AlertDialogAction onClick={agree}>{st.connect}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    </>
  );
};

/** 「添加文件夹…」（12-17 用户：从云端主机上点选，手填只兜底）：每次打开都请云端那份 CC 现列一层目录（不拿旧结果冒充现状），
 *  先到自动找到的数据文件夹所在那层；数据文件夹带账套数，已添加的勾上且不能再选（按云端此刻报的数据文件夹判，移除了就回到可选）；
 *  云端报来的数据文件夹 / 账套数 / 查找时刻变了就重列这一层。选中或手填后交云端核，按编号等它回结果。 */
export const CloudAddPlace: FC<{ api: Desktop; onClose: () => void }> = ({ api, onClose }) => {
  const [status] = useCloudStatus(api);
  const ready = status?.state === "connected" && !!status.cloud;
  const places = status?.places ?? [];
  const [at, setAt] = useState<string | null>(null);
  const [asking, setAsking] = useState("");
  const [listing, setListing] = useState<CloudBrowse | null>(null);
  const [failed, setFailed] = useState("");
  const [path, setPath] = useState("");
  const [asked, setAsked] = useState("");
  const [error, setError] = useState("");
  const answer = status?.cloud?.add;
  const browsed = status?.cloud?.browse;
  const firstPlace = places[0]?.path ?? "";
  useEffect(() => {
    if (at === null && ready) setAt(firstPlace ? parentPath(firstPlace) : "");
  }, [at, ready, firstPlace]);
  // 云端这边变了（加 / 删数据文件夹、账套数、重新查找）就重列当前这一层
  const changes = `${places.map((place) => `${place.path}:${place.ledgers}`).join("|")}|${status?.cloud?.scannedAt ?? 0}`;
  useEffect(() => {
    if (!ready || at === null) return;
    let alive = true;
    setFailed("");
    void api.call("cloud_browse", { path: at }).then((result) => {
      if (!alive) return;
      if (result.ok && typeof result.id === "string") setAsking(result.id);
      else setFailed(st.pathNotUsable);
    });
    return () => {
      alive = false;
    };
  }, [api, ready, at, changes]);
  useEffect(() => {
    if (!asking || browsed?.id !== asking) return;
    setAsking("");
    setListing(browsed);
    setFailed(browsed.code === "ok" ? "" : addPlaceFailure(browsed.code));
  }, [asking, browsed]);
  useEffect(() => {
    if (!asked || answer?.id !== asked) return;
    const failure = addPlaceFailure(String(answer.code ?? ""));
    if (!failure) return onClose();
    setAsked("");
    setError(failure);
  }, [asked, answer, onClose]);
  const submit = async () => {
    setError("");
    const result = await api.call("cloud_add_place", { path: path.trim() });
    if (!result.ok || typeof result.id !== "string") return setError(st.pathNotUsable);
    setAsked(result.id);
  };
  const added = (entry: string) => places.find((place) => samePath(place.path, entry));
  // 只显示这一层此刻的结果：换了一层、还没回来时不显示上一层的
  const shown = listing && at !== null && samePath(listing.path, at) ? listing : null;
  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent aria-describedby={undefined} data-slot="cc-cloud-add-place-dialog"
        className="z-(--cc-z-confirm) max-w-(--cc-dialog-w-sm)">
        <DialogHeader>
          <DialogTitle>{st.addFolder}</DialogTitle>
        </DialogHeader>
        {!ready ? (
          status?.state === "connected" ? (
            <div className="flex items-center gap-(--cc-space-6) text-muted-foreground text-body" data-slot="cc-cloud-add-place-waiting">
              <Spinner />
              {st.cloudStep.finding}
            </div>
          ) : (
            <span className="cc-status-line text-body" data-status="offline" data-slot="cc-cloud-add-place-offline">
              <span className="cc-status-dot" />
              {st.notConnected}
            </span>
          )
        ) : (
          <>
            <nav className="flex min-w-0 flex-wrap items-center gap-(--cc-space-4) text-body" data-slot="cc-cloud-add-place-crumbs">
              <Button variant="ghost" size="sm" onClick={() => setAt("")}>{st.cloudExpress}</Button>
              {crumbsOf(at ?? "").map((crumb) => (
                <span key={crumb.path} className="flex items-center gap-(--cc-space-4)">
                  <ChevronRightIcon className="size-(--cc-icon-sm) text-muted-foreground" />
                  <Button variant="ghost" size="sm" onClick={() => setAt(crumb.path)}>{crumb.name}</Button>
                </span>
              ))}
            </nav>
            <div className="max-h-(--cc-picker-list-h) overflow-y-auto rounded-md border" data-slot="cc-cloud-add-place-list">
              {asking && !shown && (
                <div className="flex items-center gap-(--cc-space-6) p-(--cc-space-12) text-muted-foreground text-body">
                  <Spinner />
                  {st.scanning}
                </div>
              )}
              {failed && !asking && <p role="alert" className="p-(--cc-space-12) text-danger text-body">{failed}</p>}
              {shown && !failed && !shown.entries.length && (
                <p className="p-(--cc-space-12) text-muted-foreground text-body">{st.noFolders}</p>
              )}
              {shown && !failed && shown.entries.map((entry) => {
                const done = added(entry.path);
                const count = done ? done.ledgers : entry.ledgers;
                const root = entry.ledgers !== null || !!done;
                const picked = !done && samePath(path, entry.path);
                return (
                  <div data-marquee-host="" key={entry.path} className="cc-settings-row text-body" data-slot="cc-cloud-add-place-entry"
                    data-added={done ? "" : undefined}>
                    {root ? (
                      <Checkbox checked={!!done || picked} disabled={!!done} aria-label={entry.name}
                        onCheckedChange={(on) => setPath(on ? entry.path : "")} />
                    ) : (
                      <FolderIcon className="size-(--cc-icon-sm) shrink-0 text-muted-foreground" />
                    )}
                    <Button variant="ghost" className="h-auto min-w-0 flex-1 flex-col items-start" disabled={!!done}
                      onClick={() => (root ? setPath(picked ? "" : entry.path) : setAt(entry.path))}>
                      <Marquee as="div" className="max-w-full truncate" title={entry.path}>{entry.name}</Marquee>
                      {count !== null && count >= 0 && <div className="text-muted-foreground text-caption">{st.ledgerCount(count)}</div>}
                    </Button>
                    {!root && (
                      <Button variant="ghost" size="icon-sm" className="cc-tap" aria-label={entry.name} onClick={() => setAt(entry.path)}>
                        <ChevronRightIcon />
                      </Button>
                    )}
                  </div>
                );
              })}
            </div>
          </>
        )}
        <Field>
          <FieldLabel htmlFor="cc-cloud-add-place-path">{st.path}</FieldLabel>
          <Input id="cc-cloud-add-place-path" value={path} autoComplete="off" disabled={!ready} onChange={(e) => setPath(e.target.value)}
            data-slot="cc-cloud-add-place-path" />
        </Field>
        <DialogFooter>
          {asked && !error && <Spinner className="me-auto" />}
          {error && <span role="alert" className="me-auto text-danger text-body">{error}</span>}
          <Button variant="outline" onClick={onClose}>
            {t("cancel")}
          </Button>
          <Button disabled={!ready || !!asked || !path.trim() || !!added(path.trim())} onClick={() => void submit()}>
            {st.addFolder}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

/** 每类一行与位置行开头的展开箭头（打开时转 90°）；hidden 时只占位，让同一列对齐（设置里本地 Express 一行同用）。 */
export function Caret({ hidden = false }: { hidden?: boolean }) {
  return (
    <ChevronRightIcon
      aria-hidden
      className={cn("cc-caret size-(--cc-icon-sm) shrink-0 text-muted-foreground", hidden && "invisible")}
    />
  );
}
