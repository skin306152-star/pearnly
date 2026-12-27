// 手机连着电脑的那一条（ADR-030）：把 vendor/openuu 的连接、解码包成界面要的几样——画面、点按、滚动、打字、文件、终端。
// 界面（components/remote/control.tsx）只认下面的 RemoteLink，展示页（kit）用假的一条。
import { probeHevcWebCodecsSupport, WindowVideoDecoder } from "@/vendor/openuu/media.js";
import { OpenUUHybridClient } from "@/vendor/openuu/transport.js";
import type { Offer, Relay } from "@/lib/remote";
import { reportCaught } from "./caught";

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
  press: (x: number, y: number) => void;
  drag: (x: number, y: number) => void;
  release: (x: number, y: number) => void;
  scroll: (x: number, y: number, dx: number, dy: number, phase: "begin" | "move" | "end") => void;
  text: (value: string) => void;
  key: (keyCode: number, modifiers?: number) => void;
  roots: () => Promise<Folder>;
  list: (path: string) => Promise<Folder>;
  makeFolder: (path: string) => Promise<void>;
  rename: (from: string, to: string) => Promise<void>;
  remove: (path: string, folder: boolean) => Promise<void>;
  /** 传一段给电脑：写到 `total` 电脑才改成正式名字（之前是旁边的半截文件，PART）。`progress` 是电脑已写下的位置。 */
  sendPiece: (id: string, path: string, piece: Blob, offset: number, total: number, progress: (at: number) => void) => Promise<void>;
  /** 从 `offset` 起取一段（最多 `max` 字节，按顺序交给 `data`），回电脑上这个文件此刻多大。 */
  takePiece: (id: string, path: string, offset: number, max: number, data: (bytes: Uint8Array<ArrayBuffer>) => void) => Promise<number>;
  stopTransfer: (id: string) => void;
  /** 电脑上这个文件多大；没有这个文件是 -1。 */
  sizeOf: (path: string) => Promise<number>;
  terminal: (cols: number, rows: number, output: (data: Uint8Array) => void, closed: (lost: boolean) => void) => Promise<TerminalPipe>;
  close: () => void;
}

export type LinkEvents = { onPicture: () => void; onSize: () => void; /** 走直连还是中转、来回一趟多少毫秒（每 2 秒量一次）。 */ onRoute: (route: "direct" | "relay", rtt: number) => void; onLost: () => void };

const DESKTOP = { bundle: "__openuu_full_desktop__", window: 0x7fffff00 } as const;
const FS_TIMEOUT_MS = 20_000;
const CONNECT_TIMEOUT_MS = 20_000;
// 传着的一段这么久没有动静就当这一段失败，人可以重试（从断的地方接着）
const PIECE_STALL_MS = 45_000;
// 每 2 秒问一次对方；这么久什么都没收到就是断了，不等系统报（切网络时系统要一两分钟才报）
const SILENT_MS = 10_000;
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

/** 文件或终端在电脑上没做成：message 是电脑给的原因（系统原文，英文；给人看用 lib/remote-transfers.ts 的 failureText）。 */
export class RemoteFailure extends Error {}
/** 连接断了，这件没做完。 */
export class LinkLost extends Error {}
/** 不是电脑说的原因、也不是断线：是我们自己出错，要回传。 */
export const unexpected = (error: unknown) => !(error instanceof RemoteFailure || error instanceof LinkLost);

export async function openLink(offer: Offer, relay: Relay, events: LinkEvents): Promise<RemoteLink> {
  let canvas: HTMLCanvasElement | null = null;
  let last: VideoFrame | null = null;
  let logical = { width: 0, height: 0 };
  let seen = false;
  let hevc = await probeHevcWebCodecsSupport();
  let next = 1;
  let heard = Date.now();
  let over = false;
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
  const quality = () => client.sendControl({ type: "stream_quality", quality_mode: 0, max_long_edge: 0, max_fps: 0, max_bitrate_kbps: 0, prefer_hevc: hevc, hevc_unsupported: !hevc });
  const keyframe = () => client.sendControl({ type: "request_keyframe", window_id: DESKTOP.window });
  const decoder = new WindowVideoDecoder(
    DESKTOP.window,
    (_window, frame, meta) => {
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
    },
    keyframe,
    () => {
      if (!hevc) return;
      hevc = false;
      quality();
    },
  );

  const client = new OpenUUHybridClient({
    onVideoFrame: (codec, flags, window, at, width, height, payload) => {
      heard = Date.now();
      if (window === DESKTOP.window) decoder.decodePacket(codec, flags, at, width, height, payload);
    },
    onTelemetry: (now) => {
      heard = Date.now();
      events.onRoute(now.p2pActive ? "direct" : "relay", now.rttMs);
    },
    onTransportUpgraded: keyframe,
    onRelayFallback: keyframe,
    onDisconnected: () => lost(),
    onControlEvent: (event) => {
      heard = Date.now();
      const id = String(event.transfer_id ?? "");
      if (event.type === "fs_response") {
        const found = waiting.get(Number(event.req_id));
        if (!found) return;
        clearTimeout(found.timer);
        waiting.delete(Number(event.req_id));
        found.done(event as Reply);
      } else if (event.type === "fs_transfer_progress") uploads.get(id)?.(event);
      else if (event.type === "fs_download_chunk") downloads.get(id)?.(event);
      else if (event.type === "term_open_resp" || event.type === "term_data" || event.type === "term_close") terminals.get(Number(event.term_id))?.(event);
    },
  });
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
    document.removeEventListener("visibilitychange", back);
    decoder.close();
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
  client.sendControl({ type: "start_session", bundle_id: DESKTOP.bundle, window_id: DESKTOP.window, max_fps: 60, codec: hevc ? 2 : 1 });

  const mouse = (x: number, y: number, event_type: number, button = 0, click_count = 0) =>
    client.sendControl({ type: "mouse", window_id: DESKTOP.window, x, y, event_type, button, click_count, modifiers: 0 });
  const ask = (payload: Record<string, unknown>) =>
    new Promise<Record<string, unknown>>((resolve, reject) => {
      const id = next++;
      if (over) return reject(new LinkLost());
      const done = (reply: Reply) => (reply.ok ? resolve(reply.result_json ?? {}) : reject(reply.lost ? new LinkLost() : new RemoteFailure(reply.error ?? "")));
      waiting.set(id, { done, timer: setTimeout(() => (waiting.delete(id), done({ ok: false })), FS_TIMEOUT_MS) });
      client.sendControl({ type: "fs_req", req_id: id, ...payload });
    });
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
        timer = setTimeout(() => fail(new RemoteFailure("")), PIECE_STALL_MS);
      };
      listeners.set(id, (event) => {
        wait();
        hear(event, finish, fail);
      });
      wait();
      start(fail);
    });

  return {
    size: () => logical,
    attach: (target) => {
      canvas = target;
      paint();
    },
    click: (x, y, button, count = 1) => {
      const code = button === "right" ? 1 : 0;
      mouse(x, y, 0, code);
      mouse(x, y, 1, code, count);
      mouse(x, y, 2, code, count);
    },
    press: (x, y) => mouse(x, y, 1, 0, 1),
    drag: (x, y) => mouse(x, y, 3, 0, 1),
    release: (x, y) => mouse(x, y, 2, 0, 1),
    scroll: (x, y, dx, dy, phase) =>
      client.sendControl({ type: "scroll", window_id: DESKTOP.window, x, y, delta_x: dx, delta_y: dy, is_continuous: true, modifiers: 0, scroll_phase: { begin: 1, move: 2, end: 4 }[phase], momentum_phase: 0 }),
    text: (value) => client.sendControl({ type: "text_commit", window_id: DESKTOP.window, text: value }),
    key: (key_code, modifiers = 0) => {
      const send = (is_down: boolean) => client.sendControl({ type: "key", window_id: DESKTOP.window, key_code, is_down, is_repeat: false, modifiers });
      send(true);
      setTimeout(() => send(false), 30);
    },
    roots: async () => {
      const found = await ask({ op: "get_roots" });
      const separator = String(found.path_separator || "\\");
      const roots = (found.roots as { label: string; path: string }[] | undefined) ?? [];
      return { ...FOLDER_ROOT, separator, entries: roots.map((root) => ({ name: root.label, path: root.path, is_dir: true, size: 0, modified_ms: 0 })) };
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
    sendPiece: async (id, path, piece, offset, total, progress) => {
      const bytes = new Uint8Array(await piece.arrayBuffer());
      if (over) throw new LinkLost();
      await transfer(uploads, id, (event, finish, fail) => {
        if (event.state === 0) finish();
        else if (event.state === 1 || event.state === 2) progress(Number(event.transferred_bytes ?? offset));
        else fail(transferError(event));
      }, (fail) => void client.sendFileTransfer(id, path, bytes, offset, total).catch((error: unknown) => {
        if (!over) reportCaught(error, "remote");
        fail(over ? new LinkLost() : new RemoteFailure(""));
      }));
    },
    takePiece: async (id, path, offset, max_bytes, data) => {
      if (over) throw new LinkLost();
      let total = 0;
      const whole = transfer(downloads, id, (event, finish, fail) => {
        if (typeof event.state === "number") return fail(transferError(event));
        total = Number(event.total_bytes ?? 0);
        data(toBytes(String(event.data_b64 ?? "")));
        if (event.done) finish();
      }, (fail) => void ask({ op: "download", transfer_id: id, path, offset, max_bytes }).catch((error: unknown) => {
        if (unexpected(error)) reportCaught(error, "remote");
        fail(error);
      }));
      await whole;
      return total;
    },
    sizeOf: async (path) => {
      try {
        return Number(((await ask({ op: "stat", path })).entry as Entry | undefined)?.size ?? -1);
      } catch (error) {
        if (error instanceof RemoteFailure) return -1;
        throw error;
      }
    },
    stopTransfer: (id) => void ask({ op: "cancel_transfer", transfer_id: id }).catch((error: unknown) => {
      if (unexpected(error)) reportCaught(error, "remote"); // 取消只是请电脑别再传，这边已经不等它了
    }),
    terminal: (cols, rows, output, closed) =>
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
              write: (value) => client.sendControl({ type: "term_data", term_id, data_b64: toText(encoder.encode(value)) }),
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
        client.sendControl({ type: "term_open", term_id, cols, rows, shell: "", cwd: "" });
      }),
    close: () => {
      client.close();
      stop();
    },
  };
}
