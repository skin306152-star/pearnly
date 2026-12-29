// 手机连着电脑的那一条（ADR-030）：把 vendor/openuu 的连接、解码包成界面要的几样——画面、点按、滚动、打字、文件、终端。
// 界面（components/remote/control.tsx）只认下面的 RemoteLink，展示页（kit）用假的一条。
import { probeHevcWebCodecsSupport, WindowVideoDecoder } from "@/vendor/openuu/media.js";
import { OpenUUHybridClient } from "@/vendor/openuu/transport.js";
import { ConnectError, type Offer, type Relay } from "@/lib/remote";
import { Road } from "@/lib/remote-road";
import { DesktopVideoDecoder, openView, VIEW_STEPS } from "@/lib/remote-view";
import { isDesktopApp } from "@/lib/desktop";
import { rc } from "@/i18n";
import { reportCaught } from "./caught";
import type { Pace } from "./remote-pace";

export type Entry = { name: string; path: string; is_dir: boolean; size: number; modified_ms: number };
export type Folder = { path: string; parent: string; separator: string; entries: Entry[] };
export type TerminalPipe = { write: (text: string) => void; resize: (cols: number, rows: number) => void; close: () => void };
/** 修饰键按位：同 vendor 的约定（1 Shift、2 Ctrl、4 Alt、8 Win）。 */
export const MOD = { shift: 1, ctrl: 2, alt: 4, win: 8 } as const;

export interface RemoteLink {
  /** 画面大小变了（电脑上的逻辑像素，点按坐标按它算）。 */
  size: () => { width: number; height: number };
  attach: (canvas: HTMLCanvasElement) => void;
  click: (x: number, y: number, button: "left" | "right", count?: number) => void;
  /** 鼠标移过去，不按键。 */
  hover: (x: number, y: number) => void;
  press: (x: number, y: number, button?: "left" | "middle" | "right", count?: number) => void;
  drag: (x: number, y: number, button?: "left" | "middle" | "right") => void;
  release: (x: number, y: number, button?: "left" | "middle" | "right") => void;
  scroll: (x: number, y: number, dx: number, dy: number, phase: "begin" | "move" | "end") => void;
  text: (value: string) => void;
  /** 把这段字放进电脑的剪贴板；紧跟着发的粘贴键，电脑会等它放好。 */
  clip: (text: string) => void;
  key: (keyCode: number, modifiers?: number) => void;
  roots: () => Promise<Folder>;
  list: (path: string) => Promise<Folder>;
  makeFolder: (path: string) => Promise<void>;
  rename: (from: string, to: string) => Promise<void>;
  remove: (path: string, folder: boolean) => Promise<void>;
  /** 传一段给电脑：写到 `total` 电脑才改成正式名字（之前是旁边的半截文件，PART）。`progress` 是电脑已写下的位置。 */
  sendPiece: (id: string, path: string, piece: Blob, offset: number, total: number, progress: (at: number) => void, /** 前面还有没写完的段 */ behind?: boolean) => Promise<void>;
  /** 从 `offset` 起取一段（最多 `max` 字节，按顺序交给 `data`），回电脑上这个文件此刻多大。 */
  takePiece: (id: string, path: string, offset: number, max: number, data: (bytes: Uint8Array<ArrayBuffer>) => void) => Promise<number>;
  stopTransfer: (id: string) => void;
  /** 一段多大合适：直连着是小段，文件也走直连（被控组件 companion/remote-host/direct_files.rs）；走中转用大段。 */
  pieceSize: (quick?: boolean) => number;
  /** 此刻走着直连。 */
  direct: () => boolean;
  /** 电脑上这一项此刻是什么；没有是 null。 */
  stat: (path: string) => Promise<Entry | null>;
  terminal: (cols: number, rows: number, output: (data: Uint8Array) => void, closed: (lost: boolean) => void) => Promise<TerminalPipe>;
  /** 锁定、睡眠、重启、关机。Windows 收下了才算成；程序有没保存的东西时由 Windows 自己拦。 */
  power: (what: Power) => Promise<void>;
  /** 画面全速、每秒 1 帧、停下（连接与传着的文件不受影响）。 */
  pace: (pace: Pace) => void;
  /** 走哪条路、各多少 KB、升到直连几次：记进这次连接的记录，界面不标。 */
  usage: () => Usage;
  close: () => void;
}
/** 电脑的电源：锁定、睡眠、重启、关机（被控组件 companion/remote-host/power.cs）。 */
export type Power = "lock" | "sleep" | "restart" | "shutdown";
/** 经终端那条路跑一次组件自己的命令；它的退出码是 0 才回这个字。`start /wait` 后面的 `&&` 不看那个退出码（D-221，真机试过），
 *  所以明写判断；后半句挡程序崩溃时的负数。 */
const POWER_OK = "CC_POWER_OK";
/** 终端送来的窗口标题：可能就是整条命令，里面也有那个字，不能算数。 */
const TITLES = /\x1b\][^\x07\x1b]*(?:\x07|\x1b\\?|$)/g;
const powerCommand = (what: Power) => `cmd.exe /d /c "start "" /wait /b "%ProgramFiles%\\CC Remote Control\\CC-Remote-Control.exe" --power ${what} & if not errorlevel 1 if errorlevel 0 echo ${POWER_OK}"`;

export type Usage = { link: "direct" | "relay"; relay_kb: number; direct_kb: number; switches: number };

export type LinkEvents = { onPicture: () => void; onSize: () => void; /** 来回一趟多少毫秒（每 2 秒量一次）。 */ onRtt: (ms: number) => void; onLost: () => void; /** 这一端放不出画面（CC 桌面版解不了）：连接还在，文件、终端照用。 */ onBlind?: (reason: string) => void; /** 电脑上复制了一段字；复制的不是文字时是空串。 */ onClip?: (text: string) => void };

const BUTTON = { left: 0, right: 1, middle: 2 } as const;
const DESKTOP = { bundle: "__openuu_full_desktop__", window: 0x7fffff00 } as const;
const FS_TIMEOUT_MS = 20_000, POWER_TIMEOUT_MS = 20_000;
const CONNECT_TIMEOUT_MS = 20_000;
// 传着的一段这么久没有动静就当这一段失败，人可以重试（从断的地方接着）
const PIECE_STALL_MS = 45_000, DIRECT_STALL_MS = 12_000;
// 每 2 秒问一次对方；这么久什么都没收到就是断了，不等系统报（切网络时系统要一两分钟才报）
const SILENT_MS = 10_000;
const RELAY_PIECE = 4 * 1024 * 1024, DIRECT_PIECE = 128 * 1024;
/** 线路快的时候直连一段这么大：组件一段最多收这么多（companion/remote-host/direct_files.rs 的 MAX_PIECE）。 */
const DIRECT_BIG = 256 * 1024;
/** 直连的一小段夹在终端数据里送，用这个保留的终端号。 */
const DIRECT_TERM = 0xffffffff;
/** 走着中转时隔多久再试直连：前几次密一些，之后一分钟一次。 */
const DIRECT_RETRY_MS = [10_000, 20_000, 30_000, 60_000];
/** 电脑上没传完的半截文件的名字：正式名字后面接这个。 */
export const PART = ".cc-part";
const FOLDER_ROOT: Folder = { path: "", parent: "", separator: "\\", entries: [] };
type Reply = { ok?: boolean; lost?: boolean; error?: string; result_json?: Record<string, unknown> };
type Control = Record<string, unknown> & { type: string };
// 传文件的状态（电脑给的）：0 完成、1 开始、2 在传、3 失败、4 已取消；-1 是这边补的：连接断了
const LOST = -1;
const transferError = (event: Control) => (event.state === LOST ? new LinkLost() : new RemoteFailure(event.state === 4 ? "cancelled" : String(event.error ?? "")));

const toBytes = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
const toText = (bytes: Uint8Array) => {
  let out = "";
  for (let i = 0; i < bytes.length; i += 0x8000) out += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(out);
};

/** 直连的一小段：方向 1 字节、编号、路径（各带 2 字节长度）、从哪、总大小、这段多长（各 8 字节）、内容；大端。 */
function writePiece(id: string, path: string, offset: number, total: number, body: Uint8Array): Uint8Array {
  const texts = [id, path].map((text) => new TextEncoder().encode(text));
  const out = new Uint8Array(1 + texts.reduce((sum, text) => sum + 2 + text.length, 0) + 24 + body.length);
  const view = new DataView(out.buffer);
  let at = 1;
  for (const text of texts) {
    view.setUint16(at, text.length);
    out.set(text, at + 2);
    at += 2 + text.length;
  }
  for (const number of [offset, total, body.length]) {
    view.setBigUint64(at, BigInt(number));
    at += 8;
  }
  out.set(body, at);
  return out;
}
function readPiece(data: Uint8Array<ArrayBuffer>): { id: string; total: number; body: Uint8Array<ArrayBuffer> } {
  const view = new DataView(data.buffer, data.byteOffset);
  const idSize = view.getUint16(1), pathSize = view.getUint16(3 + idSize), at = 5 + idSize + pathSize;
  return { id: new TextDecoder().decode(data.subarray(3, 3 + idSize)), total: Number(view.getBigUint64(at + 8)), body: data.subarray(at + 24) };
}

/** 文件或终端在电脑上没做成：message 是电脑给的原因（系统原文，英文；给人看用 lib/remote-transfers.ts 的 failureText）。 */
export class RemoteFailure extends Error {}
/** 连接断了，这件没做完。 */
export class LinkLost extends Error {}
/** 前面还有没写完的段，这时直连断了、只剩中转：这一段先不送，等前面的写完。 */
export class NotYet extends RemoteFailure {}
/** 选好以后手机上那个文件又变了、挪走了：浏览器不再让读。 */
export const phoneFileChanged = (error: unknown) => error instanceof DOMException && /^Not(Readable|Found)Error$/.test(error.name);
/** 不是电脑说的原因、也不是断线、也不是手机上的文件变了：是我们自己出错，要回传。 */
export const unexpected = (error: unknown) => !(error instanceof RemoteFailure || error instanceof LinkLost || phoneFileChanged(error));

export async function openLink(offer: Offer, relay: Relay, events: LinkEvents): Promise<RemoteLink> {
  // CC 桌面版自己解码，只收 H.264。开不了只是没有画面：文件、终端不靠它
  const inCc = isDesktopApp();
  let blind = "";
  const view = inCc ? await openView().catch((error: unknown) => {
    if (!(error instanceof ConnectError)) reportCaught(error, "remote");
    blind = error instanceof ConnectError ? error.reason : "no_picture";
    return null;
  }) : null;
  let step = 0; // 在 CC 里看时降到第几档（VIEW_STEPS）；只降不升，免得来回跳
  let canvas: HTMLCanvasElement | null = null;
  let last: VideoFrame | null = null;
  let logical = { width: 0, height: 0 };
  let seen = false;
  let hevc = !inCc && (await probeHevcWebCodecsSupport());
  let next = 1;
  let heard = Date.now();
  let direct = false;
  let again: ReturnType<typeof setTimeout> | undefined;
  let tried = 0;
  let over = false, up = false;
  let paced: Pace = "full";
  let refuse: ((why: unknown) => void) | null = null; // 还没连成时有值：这时断了算没连上，由 openLink 抛出
  const waiting = new Map<number, { done: (reply: Reply) => void; timer: ReturnType<typeof setTimeout> }>();
  const uploads = new Map<string, (event: Control) => void>();
  const downloads = new Map<string, (event: Control) => void>();
  const terminals = new Map<number, (event: Control) => void>();

  const paint = () => {
    if (!canvas || !last) return;
    if (canvas.width !== last.displayWidth || canvas.height !== last.displayHeight) {
      canvas.width = last.displayWidth;
      canvas.height = last.displayHeight;
    }
    canvas.getContext("2d", { alpha: false })?.drawImage(last, 0, 0);
  };
  const quality = () => client.sendControl({ type: "stream_quality", quality_mode: 0, max_long_edge: view ? VIEW_STEPS[step].edge : 0, max_fps: paced === "still" ? 1 : view ? VIEW_STEPS[step].fps : 0, max_bitrate_kbps: 0, prefer_hevc: hevc, hevc_unsupported: !hevc });
  const keyframe = () => client.sendControl({ type: "request_keyframe", window_id: DESKTOP.window });
  const show = (_window: number, frame: VideoFrame, meta: { logicalWidth: number; logicalHeight: number }) => {
    last?.close();
    last = frame;
    const width = meta.logicalWidth || frame.displayWidth, height = meta.logicalHeight || frame.displayHeight;
    if (width !== logical.width || height !== logical.height) {
      logical = { width, height };
      events.onSize();
    }
    paint();
    if (!seen) {
      seen = true;
      events.onPicture();
    }
  };
  const cannotShow = (reason: string) => {
    if (over) return;
    blind = reason;
    if (!up) return; // 还没连成：连上以后再说（见下面）
    client.sendControl({ type: "stop_session", window_id: DESKTOP.window }); // 不看了，对方也别再送
    events.onBlind?.(reason);
  };
  const decoder = inCc && !view ? null : view ? new DesktopVideoDecoder(view, DESKTOP.window, show, keyframe, () => cannotShow("no_picture"), () => {
    if (step >= VIEW_STEPS.length - 1) return;
    step++;
    quality();
  }) : new WindowVideoDecoder(DESKTOP.window, show, keyframe, () => {
    if (!hevc) return;
    hevc = false;
    quality();
  });

  const client = new OpenUUHybridClient({
    onVideoFrame: (codec, flags, window, at, width, height, payload) => {
      heard = Date.now();
      if (window === DESKTOP.window) decoder?.decodePacket(codec, flags, at, width, height, payload);
    },
    onTelemetry: (now) => {
      heard = Date.now();
      if (now.p2pActive !== direct || !again) {
        direct = now.p2pActive;
        clearTimeout(again);
        if (direct) tried = 0;
        else seekDirect();
      }
      events.onRtt(now.rttMs);
    },
    onTransportUpgraded: () => (road.upgraded(), keyframe()),
    onRelayFallback: () => (road.fell(), keyframe()),
    onDirectPong: (at) => road.confirmed(at),
    onDisconnected: () => lost(),
    onControlEvent: (event) => {
      heard = Date.now();
      const id = String(event.transfer_id ?? "");
      if (event.type === "clipboard_sync") return void ((event.clip_kind ?? 0) === 0 && events.onClip?.(typeof event.text === "string" ? event.text : ""));
      if (event.type === "fs_response") {
        road.answered(Number(event.req_id));
        const found = waiting.get(Number(event.req_id));
        if (!found) return;
        clearTimeout(found.timer);
        waiting.delete(Number(event.req_id));
        found.done(event as Reply);
      } else if (event.type === "fs_transfer_progress") (uploads.get(id) ?? (event.state === 3 ? downloads.get(id) : undefined))?.(event);
      else if (event.type === "fs_download_chunk") downloads.get(id)?.(event);
      else if (event.type === "term_data" && event.term_id === DIRECT_TERM) {
        const piece = readPiece(toBytes(String(event.data_b64 ?? "")));
        downloads.get(piece.id)?.({ type: "fs_download_chunk", total_bytes: piece.total, bytes: piece.body, done: true });
      } else if (event.type === "term_open_resp" || event.type === "term_data" || event.type === "term_close") terminals.get(Number(event.term_id))?.(event);
    },
  });
  /** 键盘、鼠标、打的字都从这里出去：中转与直连换路时不乱（remote-road.ts）。 */
  const road = new Road(client, () => next++);
  const seekDirect = () => {
    again = setTimeout(() => {
      if (over || direct) return;
      tried++;
      if (document.visibilityState === "visible") client.retryDirect();
      seekDirect();
    }, DIRECT_RETRY_MS[Math.min(tried, DIRECT_RETRY_MS.length - 1)]);
  };
  // 手机从后台回来：先给几秒确认，不把睡着的那段时间算成没有动静
  const back = () => document.visibilityState === "visible" && (heard = Date.now() - SILENT_MS / 2);
  const watch = setInterval(() => document.visibilityState === "visible" && Date.now() - heard > SILENT_MS && lost(), 2000);
  document.addEventListener("visibilitychange", back);
  const lost = () => {
    if (over) return;
    if (refuse) return refuse(new LinkLost());
    client.close();
    stop();
    events.onLost();
  };
  const stop = () => {
    if (over) return;
    over = true;
    clearInterval(watch);
    clearTimeout(again);
    document.removeEventListener("visibilitychange", back);
    road.close();
    decoder?.close();
    last?.close();
    last = null;
    for (const found of waiting.values()) {
      clearTimeout(found.timer);
      found.done({ ok: false, lost: true });
    }
    waiting.clear();
    const gone = { type: "term_close", state: LOST };
    for (const tell of [...uploads.values(), ...downloads.values(), ...terminals.values()]) tell(gone);
  };

  let late: ReturnType<typeof setTimeout> | undefined;
  try {
    await Promise.race([
      client.connect({ ticket: offer.ticket, pin: offer.pin, relayUrl: relay.url, relayAuthToken: relay.token }),
      new Promise((_resolve, reject) => {
        refuse = reject;
        late = setTimeout(() => reject(new LinkLost()), CONNECT_TIMEOUT_MS);
      }),
    ]);
  } catch (error) {
    client.close();
    stop();
    throw error;
  } finally {
    clearTimeout(late);
    refuse = null;
  }
  heard = Date.now();
  quality();
  const startPicture = () => client.sendControl({ type: "start_session", bundle_id: DESKTOP.bundle, window_id: DESKTOP.window, max_fps: view ? VIEW_STEPS[step].fps : 60, codec: hevc ? 2 : 1 });
  up = true;
  if (!blind) startPicture();
  else setTimeout(() => cannotShow(blind)); // 等调用方拿到这条连接以后再说

  /** 上一个键按下以后要过一会儿才送松开（D-258）。下一个动作先到，就先把它送了：不然那边 Ctrl、Alt、Shift、Windows 键还按着，
   *  「全选」后马上退格成了 Ctrl + 退格。页面卡的时候定时器更晚，更容易碰上。鼠标只是移过去、拖到一半不算动作。 */
  let lift: (() => void) | undefined;
  const mouse = (x: number, y: number, event_type: number, button = 0, click_count = 0) =>
    road.send({ type: "mouse", window_id: DESKTOP.window, x, y, event_type, button, click_count, modifiers: 0 });
  const ask = (payload: Record<string, unknown>) =>
    new Promise<Record<string, unknown>>((resolve, reject) => {
      const id = next++;
      if (over) return reject(new LinkLost());
      const done = (reply: Reply) => (reply.ok ? resolve(reply.result_json ?? {}) : reject(reply.lost ? new LinkLost() : new RemoteFailure(reply.error ?? "")));
      waiting.set(id, { done, timer: setTimeout(() => (waiting.delete(id), done({ ok: false })), FS_TIMEOUT_MS) });
      client.sendControl({ type: "fs_req", req_id: id, ...payload });
    });
  /** 小段此刻真的能走直连：通道已经在关、状态还没更新的那一下，`sendControl` 会悄悄改走中转，那里流量按量计。 */
  const openNow = () => direct && client.directOpen();
  /** 一段的收发：按编号听电脑说到哪了，久没动静当失败。 */
  const transfer = (
    listeners: Map<string, (event: Control) => void>, id: string,
    hear: (event: Control, finish: () => void, fail: (why: unknown) => void) => void, start: (fail: (why: unknown) => void) => void,
  ) =>
    new Promise<void>((resolve, reject) => {
      let timer: ReturnType<typeof setTimeout> | undefined;
      const leave = () => {
        clearTimeout(timer);
        listeners.delete(id);
      };
      const finish = () => (leave(), resolve());
      const fail = (why: unknown) => (leave(), reject(why));
      const wait = () => {
        clearTimeout(timer);
        timer = setTimeout(() => fail(new RemoteFailure("")), direct ? DIRECT_STALL_MS : PIECE_STALL_MS);
      };
      listeners.set(id, (event) => {
        wait();
        hear(event, finish, fail);
      });
      wait();
      start(fail);
    });

  const terminal = (cols: number, rows: number, shell: string, output: (data: Uint8Array) => void, closed: (lost: boolean) => void): Promise<TerminalPipe> =>
    new Promise((resolve, reject) => {
        if (over) return reject(new LinkLost());
        const term_id = next++;
        let open = false;
        const late = setTimeout(() => (terminals.delete(term_id), reject(new RemoteFailure(""))), FS_TIMEOUT_MS);
        const encoder = new TextEncoder();
        terminals.set(term_id, (event) => {
          clearTimeout(late);
          if (event.type === "term_open_resp") {
            if (!event.ok) {
              terminals.delete(term_id);
              return reject(new RemoteFailure(String(event.error ?? "")));
            }
            open = true;
            return resolve({
              write: (value) => road.send({ type: "term_data", term_id, data_b64: toText(encoder.encode(value)) }),
              resize: (c, r) => client.sendControl({ type: "term_resize", term_id, cols: c, rows: r }),
              close: () => {
                terminals.delete(term_id);
                client.sendControl({ type: "term_close", term_id });
              },
            });
          }
          if (event.type === "term_data") {
            const bytes = toBytes(String(event.data_b64 ?? ""));
            output(bytes);
            return client.sendControl({ type: "term_credit", term_id, credit_bytes: bytes.length });
          }
          terminals.delete(term_id);
          if (!open) return reject(event.state === LOST ? new LinkLost() : new RemoteFailure(""));
          closed(event.state === LOST);
        });
        client.sendControl({ type: "term_open", term_id, cols, rows, shell, cwd: "" });
      });
  return {
    size: () => logical,
    attach: (target) => {
      canvas = target;
      paint();
    },
    click: (x, y, button, count = 1) => {
      const code = BUTTON[button];
      lift?.();
      mouse(x, y, 0, code);
      mouse(x, y, 1, code, count);
      mouse(x, y, 2, code, count);
    },
    hover: (x, y) => mouse(x, y, 0),
    press: (x, y, button = "left", count = 1) => {
      lift?.();
      mouse(x, y, 1, BUTTON[button], count);
    },
    drag: (x, y, button = "left") => mouse(x, y, 3, BUTTON[button], 1),
    release: (x, y, button = "left") => {
      lift?.();
      mouse(x, y, 2, BUTTON[button], 1);
    },
    scroll: (x, y, dx, dy, phase) => {
      lift?.();
      road.send({ type: "scroll", window_id: DESKTOP.window, x, y, delta_x: dx, delta_y: dy, is_continuous: true, modifiers: 0, scroll_phase: { begin: 1, move: 2, end: 4 }[phase], momentum_phase: 0 });
    },
    text: (value) => {
      lift?.();
      road.send({ type: "text_commit", window_id: DESKTOP.window, text: value });
    },
    clip: (text) => road.send({ type: "clipboard_sync", content_hash: crypto.randomUUID(), clip_kind: 0, text, mime_type: "text/plain" }),
    key: (key_code, modifiers = 0) => {
      const send = (is_down: boolean) => road.send({ type: "key", window_id: DESKTOP.window, key_code, is_down, is_repeat: false, modifiers });
      lift?.();
      send(true);
      const up = () => {
        clearTimeout(timer);
        lift = undefined;
        send(false);
      };
      const timer = setTimeout(up, 30);
      lift = up;
    },
    roots: async () => {
      const found = await ask({ op: "get_roots" });
      const separator = String(found.path_separator || "\\");
      // 「个人文件夹」不单列：桌面、文档、下载都在里面，盘里也找得到
      const roots = ((found.roots as { label: string; path: string; kind: string }[] | undefined) ?? []).filter((root) => root.kind !== "home");
      return { ...FOLDER_ROOT, separator, entries: roots.map((root) => ({ name: rc.places[root.kind] ?? root.label, path: root.path, is_dir: true, size: 0, modified_ms: 0 })) };
    },
    list: async (path) => {
      const found = await ask({ op: "list_dir", path, show_hidden: false });
      const entries = ((found.entries as Entry[] | undefined) ?? []).filter((entry) => !entry.name.endsWith(PART)).sort((a, b) => Number(b.is_dir) - Number(a.is_dir) || a.name.localeCompare(b.name));
      const at = String(found.path || path);
      return { path: at, parent: String(found.parent_path ?? ""), separator: at.startsWith("/") ? "/" : "\\", entries };
    },
    makeFolder: async (path) => void (await ask({ op: "mkdir", path })),
    rename: async (from_path, to_path) => void (await ask({ op: "rename", from_path, to_path })),
    remove: async (path, recursive) => void (await ask({ op: "delete", path, recursive })),
    sendPiece: async (id, path, piece, offset, total, progress, behind = false) => {
      const bytes = new Uint8Array(await piece.arrayBuffer());
      if (over) throw new LinkLost();
      // 走中转的那种写法不核前面齐不齐，会在文件中间留洞：前面还有没写完的，就不许改走中转
      const straight = openNow() && bytes.length <= DIRECT_BIG;
      if (behind && !straight) throw new NotYet("");
      await transfer(uploads, id, (event, finish, fail) => {
        if (event.state === 0) finish();
        else if (event.state === 1 || event.state === 2) progress(Number(event.transferred_bytes ?? offset));
        else fail(transferError(event));
      }, (fail) => {
        if (straight) return client.sendControl({ type: "term_data", term_id: DIRECT_TERM, data_b64: toText(writePiece(id, path, offset, total, bytes)) });
        void client.sendFileTransfer(id, path, bytes, offset, total).catch((error: unknown) => {
        if (!over) reportCaught(error, "remote");
        fail(over ? new LinkLost() : new RemoteFailure(""));
      });
      });
    },
    pieceSize: (quick = false) => (!openNow() ? RELAY_PIECE : quick ? DIRECT_BIG : DIRECT_PIECE),
    direct: openNow,
    takePiece: async (id, path, offset, max_bytes, data) => {
      if (over) throw new LinkLost();
      let total = 0;
      const whole = transfer(downloads, id, (event, finish, fail) => {
        if (typeof event.state === "number") return fail(transferError(event));
        total = Number(event.total_bytes ?? 0);
        data(event.bytes instanceof Uint8Array ? (event.bytes as Uint8Array<ArrayBuffer>) : toBytes(String(event.data_b64 ?? "")));
        if (event.done) finish();
      }, (fail) => void ask({ op: "download", transfer_id: id, path, offset, max_bytes }).catch((error: unknown) => {
        if (unexpected(error)) reportCaught(error, "remote");
        fail(error);
      }));
      await whole;
      return total;
    },
    stat: async (path) => {
      try {
        return ((await ask({ op: "stat", path })).entry as Entry | undefined) ?? null;
      } catch (error) {
        // 只有「找不到」算没有；没回音、没权限照实说，不当成没有而盖掉它
        if (error instanceof RemoteFailure && /os error [23]\b/.test(error.message)) return null;
        throw error;
      }
    },
    stopTransfer: (id) => void ask({ op: "cancel_transfer", transfer_id: id }).catch((error: unknown) => {
      if (unexpected(error)) reportCaught(error, "remote"); // 取消只是请电脑别再传，这边已经不等它了
    }),
    terminal: (cols, rows, output, closed) => terminal(cols, rows, "", output, closed),
    power: async (what) => {
      let said = "";
      const read = new TextDecoder();
      await new Promise<void>((resolve, reject) => {
        // 重启、关机时 Windows 收下就开始断网，回音可能到不了：断了也算收下
        const done = () => said.replace(TITLES, "").includes(POWER_OK);
        const over = (lost: boolean) => (done() || lost ? resolve() : reject(new RemoteFailure("")));
        terminal(200, 4, powerCommand(what), (data) => {
          said += read.decode(data, { stream: true });
          if (done()) resolve();
        }, over).then(undefined, reject);
        setTimeout(() => reject(new RemoteFailure("")), POWER_TIMEOUT_MS);
      });
    },
    pace: (next) => {
      if (over || next === paced) return;
      const before = paced;
      paced = next;
      if (next === "paused") return client.sendControl({ type: "stop_session", window_id: DESKTOP.window });
      quality();
      if (before === "paused" && !blind) startPicture();
    },
    usage: () => {
      const now = client.usage ?? { relay: 0, direct: 0, switches: 0 };
      return { link: direct ? "direct" : "relay", relay_kb: Math.round(now.relay / 1024), direct_kb: Math.round(now.direct / 1024), switches: now.switches };
    },
    close: () => {
      client.close();
      stop();
    },
  };
}
