// 远程控制的数据层（ADR-030，服务端 pearnly_core.remote.api）。
//
// 电脑是被控端：CC 桌面版经桥（companion remote_control/panel.py）看启用没启用、装到哪一步；绑定票、谁绑了这台找站点要，
//   带本机设备密钥（只进请求体）。
// 手机是控制端：这部手机的身份是只有服务器读得到的 Cookie，页面不碰；每次连接现生成一对密钥，电脑交回的连接信息只有这一次的
//   私钥解得开（companion remote_control/seal.py），私钥不出这个页面、不存。

import { projectsReady, useProjects } from "@/lib/managed-agents/projects";
import { getMethod, postMethod, RequestError, shownError, SiteError, transientError, withRetry } from "@/lib/frappe";
import { rc } from "@/i18n";
import type { Power, Usage } from "@/lib/remote-link";
import { type Desktop, type DesktopResult, deviceKey, isDesktopApp, loadDesktopFeatures } from "@/lib/desktop";
import { withReport } from "./caught";

export const REMOTE_EVENT = "pearnly_remote";
const VIEW_QUERY = "remote";

/** 接口前缀由站点声明（connect.remote）。直接打开 ?view=remote（扫码打开的那种）时声明可能还没取回，先等它。 */
async function api(method: string): Promise<string> {
  await projectsReady();
  const prefix = useProjects.getState().connect.remote;
  if (!prefix) throw new Error("remote control is not declared on this site");
  return prefix + method;
}
const call = async <T>(method: string, args: Record<string, unknown> = {}) => postMethod<T>(await api(method), args);

/** 站点明确不许（收回了权限、账号停用），不是没连上。 */
export const turnedAway = (error: unknown) => error instanceof SiteError || (error instanceof RequestError && error.status === 403);

/** 没做成时说哪一句：没连上网说网络，别的同全站。 */
export const remoteError = (error: unknown) => (transientError(error) ? rc.reason.network : shownError(error));

export type Role = "host" | "phone" | "";

const inLine = () => /\bLine\//.test(navigator.userAgent);

/** 这个页面在远程控制里是哪一端：CC 桌面版是被控端；手机、平板、电脑的浏览器是控制端；LINE 里没有。 */
export function remoteRole(): Role {
  if (isDesktopApp()) return "host";
  return inLine() ? "" : "phone";
}

/** 侧栏出不出「远程控制」：站点声明了才有；被控端还要这一版桌面版会。 */
export async function remoteReady(role: Role): Promise<boolean> {
  if (role !== "host") return role === "phone";
  return !!(await loadDesktopFeatures()).remote;
}

// ── 被控端 ─────────────────────────────────────────────────────────────────

export type HostStatus = "off" | "downloading" | "installing" | "on" | "stopped";
export type HostState = { ok: boolean; status: HostStatus; version?: string; /** 新版已经下好，装上要人同意一次。 */ update?: string; done?: number; size?: number; /** 登记成只能远程控制、正在问着的站点。 */ sites?: string[]; active?: { phone: string; since: number } | null };
/** 添加过这台电脑的账号；added_by 是当时扫码的那台设备。 */
export type LinkedAccount = { id: string; person: string; added_by: string; bound_at: string };
export type HostSite = { device: string; /** 登记成只能远程控制的那种。 */ own?: boolean; accounts: LinkedAccount[]; active: { session: string; label: string; person: string; since: string } | null };

export const hostState = (desk: Desktop) => desk.call("remote_state") as unknown as Promise<HostState>;
export const hostEnable = (desk: Desktop) => desk.call("remote_enable") as Promise<DesktopResult & { code?: string }>;

/** 登录的人没有写账权限、这台电脑在产品那边登记不了：登记成只能远程控制，密钥只交给本机。回 false = 站点说它不归这样登记
 *  （已经有正常的登记、或被管理员移除过）。以后有写账权限的人在这台上登录，站点自己转成正常登记，不用重扫。 */
export function hostJoin(desk: Desktop): Promise<boolean> {
  joining ??= join(desk).finally(() => (joining = null)); // 同一时刻只登记一次：每次都换新密钥，两次并着跑本机会留下旧的那把
  return joining;
}
let joining: Promise<boolean> | null = null;

async function join(desk: Desktop): Promise<boolean> {
  const name = String((await desk.state()).device?.name ?? "");
  const made = await call<{ status: string; token?: string }>("register", { device_key: await deviceKey(), device_name: name });
  if (made.status === "ready") return true;
  if (made.status !== "created" || !made.token) return false;
  return !!(await desk.call("remote_join", { site: location.origin, token: made.token })).ok;
}

export async function hostSite(): Promise<HostSite> {
  return call<HostSite>("computer", { device_key: await deviceKey() });
}

/** 新发一张绑定票，回二维码里的网址（本站地址；手机自带相机扫了也打开 CC 接着绑）。票放在 # 后面，不进服务器日志。
 *  openExternalBrowser：用 LINE 的扫码去扫时，请 LINE 换到手机浏览器打开；不然绑到 LINE 自己的浏览器里，手机上的 CC 看不到。 */
export async function hostCode(): Promise<{ url: string; until: number }> {
  const made = await call<{ ticket: string; expires_in: number }>("ticket", { device_key: await deviceKey() });
  return { url: `${location.origin}/assistant?view=${VIEW_QUERY}&openExternalBrowser=1#bind=${made.ticket}`, until: Date.now() + made.expires_in * 1000 };
}

export async function hostUnlink(account: string): Promise<void> {
  await call("unbind", { device_key: await deviceKey(), account });
}

/** 断开正在控制的手机：先在本机关（马上生效，断网也行），再告诉站点。 */
export async function hostDisconnect(desk: Desktop): Promise<void> {
  await desk.call("remote_disconnect");
  await call("disconnect", { device_key: await deviceKey() });
}

export async function hostDisable(desk: Desktop): Promise<DesktopResult & { code?: string }> {
  // 先删站点上的绑定再卸载：反过来的话，卸完断了网，绑过的手机还留着，下次启用又能连
  await call("disable", { device_key: await deviceKey() });
  return (await desk.call("remote_disable")) as DesktopResult & { code?: string };
}

// ── 控制端 ─────────────────────────────────────────────────────────────────

export type Computer = { id: string; name: string; computer: string; version: string; bound_at: string; online: boolean; last_seen: string; /** 就是正在看的这台（CC 桌面版里）：不能自己控制自己。 */ here: boolean; };
export type Handheld = { name: string; last_used: string; here: boolean };
export type Devices = { computers: Computer[]; phones: Handheld[] };
/** open：这个月的中转额度还有没有；没有时只许直连（握手照常经中转）。 */
export type Relay = { url: string; token: string; open?: boolean };
export type Offer = { ticket: string; pin: string };

/** 这部手机的系统能不能看画面：要网页解码视频与音频（iPhone 系统 26 起两样才齐，安卓 Chrome 早就有）。 */
const canControl = () => typeof VideoDecoder === "function" && "AudioDecoder" in window && !!crypto.subtle;
/** 看不看得了画面：有解码接口，还要真解得了 H.264（CC 桌面版的网页内核 QtWebEngine 有接口、没这个解码器，12-27 实测）。 */
export async function canShow(): Promise<boolean> {
  return canControl() && !!(await VideoDecoder.isConfigSupported({ codec: "avc1.42E01E" }).catch(withReport(() => null, "remote")))?.supported;
}

/** 我的设备：这个账号添加过的电脑（本机、在线的在前），和用过的手机、平板。登录同一账号，在哪台设备上看都一样。 */
export const devices = async (): Promise<Devices> => call<Devices>("devices", isDesktopApp() ? { device_key: await deviceKey() } : {});
export const bind = (ticket: string) => call<{ computer: string; name: string }>("bind", { ticket });
export const renameComputer = (computer: string, name: string) => call("rename", { computer, name });
export const removeComputer = (computer: string) => call("remove", { computer });
export const keepAlive = (session: string, usage?: Usage) => call<{ ok: boolean; reason?: string; relay?: boolean }>("alive", { session, ...usage });
export const endSession = (session: string, usage?: Usage) => call("end", { session, ...usage });
/** 记进这次连接的记录：删了、盖了哪个文件，或对电脑做了什么电源操作（resumed = 重启后在登录界面接回来了）。 */
export const note = (session: string, action: "delete" | "overwrite" | "resumed" | Power, path: string) => call("note", { session, action, path });

export type Scanned = { ticket: string } | { problem: "otherCode" | "otherSite" };

/** 扫到的内容：本站的绑定网址才认。 */
export function readCode(text: string): Scanned {
  const url = URL.canParse(text) ? new URL(text) : null;
  if (!url) return { problem: "otherCode" };
  const ticket = new URLSearchParams(url.hash.slice(1)).get("bind") ?? "";
  if (url.pathname !== "/assistant" || !/^rcb_[\w-]{32,64}$/.test(ticket)) return { problem: "otherCode" };
  return url.origin === location.origin ? { ticket } : { problem: "otherSite" };
}

/** 手机自带相机扫码打开的：地址里带着票。取出来并从地址里去掉（刷新不再绑一次）。 */
export function takeTicketFromAddress(): string {
  const found = readCode(location.href);
  if (!("ticket" in found)) return "";
  history.replaceState(history.state, "", location.pathname + location.search);
  return found.ticket;
}

export class ConnectError extends Error {
  constructor(readonly reason: string) {
    super(reason);
  }
}

const bytes = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
const encoded = (value: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(value)));

/** 解开电脑封给这一次的连接信息（与 companion remote_control/seal.py 同一套：P-256 ECDH、HKDF-SHA256、AES-256-GCM）。 */
export async function unseal(sealed: string, mine: CryptoKey, session: string): Promise<Offer> {
  const box = JSON.parse(sealed) as { v: number; key: string; nonce: string; data: string };
  const text = new TextEncoder();
  const theirs = await crypto.subtle.importKey("raw", bytes(box.key), { name: "ECDH", namedCurve: "P-256" }, false, []);
  const secret = await crypto.subtle.importKey("raw", await crypto.subtle.deriveBits({ name: "ECDH", public: theirs }, mine, 256), "HKDF", false, ["deriveKey"]);
  const key = await crypto.subtle.deriveKey({ name: "HKDF", hash: "SHA-256", salt: text.encode(session), info: text.encode("pearnly-remote-v1") }, secret, { name: "AES-GCM", length: 256 }, false, ["decrypt"]);
  const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: bytes(box.nonce), additionalData: text.encode(session) }, key, bytes(box.data));
  return JSON.parse(new TextDecoder().decode(plain)) as Offer;
}

const POLL_MS = 700;

/** 连一台电脑：请它开被控，等它交回只有这里解得开的连接信息。不行抛 ConnectError（reason 是 rc.reason 的键）。
 *  after：断线后接着连时带上一次的编号。 */
export async function connectTo(computer: string, signal: AbortSignal, after = ""): Promise<{ session: string; relay: Relay; offer: Offer }> {
  const pair = (await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"])) as CryptoKeyPair;
  const made = await call<{ session?: string; relay?: Relay; reason?: string }>("connect", { computer, after, key: encoded(await crypto.subtle.exportKey("raw", pair.publicKey)) });
  if (!made.session || !made.relay) throw new ConnectError(made.reason ?? "unavailable");
  for (;;) {
    if (signal.aborted) {
      void endSession(made.session).catch(withReport(() => undefined, "remote")); // 人已离开这一页；电脑那边到点也会自己关
      throw new DOMException("aborted", "AbortError");
    }
    // 等的时候网络抖一下不算失败
    const found = await withRetry(() => call<{ status: "waiting" | "ready" | "failed"; offer?: string; reason?: string }>("offer", { session: made.session }));
    if (found.status === "ready" && found.offer) return { session: made.session, relay: made.relay, offer: await unseal(found.offer, pair.privateKey, made.session) };
    if (found.status !== "waiting") throw new ConnectError(found.reason ?? "no_answer");
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
}
