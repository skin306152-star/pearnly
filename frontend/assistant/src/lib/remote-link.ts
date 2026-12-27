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
  upload: (path: string, file: File, progress: (fraction: number) => void) => Promise<void>;
  download: (path: string, progress: (fraction: number) => void) => Promise<Blob>;
  terminal: (cols: number, rows: number, output: (data: Uint8Array) => void, closed: () => void) => Promise<TerminalPipe>;
  close: () => void;
}

export type LinkEvents = { onPicture: () => void; onSize: () => void; /** 走直连还是中转、来回一趟多少毫秒（每 2 秒量一次）。 */ onRoute: (route: "direct" | "relay", rtt: number) => void; onLost: () => void };

const DESKTOP = { bundle: "__openuu_full_desktop__", window: 0x7fffff00 } as const;
const FS_TIMEOUT_MS = 20_000;
const FOLDER_ROOT: Folder = { path: "", parent: "", separator: "\\", entries: [] };
type Reply = { ok?: boolean; error?: string; result_json?: Record<string, unknown> };
type Control = Record<string, unknown> & { type: string };

const toBytes = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
const toText = (bytes: Uint8Array) => {
  let out = "";
  for (let i = 0; i < bytes.length; i += 0x8000) out += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(out);
};

/** 文件或终端在电脑上没做成：message 是电脑给的原因（系统原文）。 */
export class RemoteFailure extends Error {}

export async function openLink(offer: Offer, relay: Relay, events: LinkEvents): Promise<RemoteLink> {
  let canvas: HTMLCanvasElement | null = null;
  let last: VideoFrame | null = null;
  let logical = { width: 0, height: 0 };
  let seen = false;
  let hevc = await probeHevcWebCodecsSupport();
  let next = 1;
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
      if (window === DESKTOP.window) decoder.decodePacket(codec, flags, at, width, height, payload);
    },
    onTelemetry: (now) => events.onRoute(now.p2pActive ? "direct" : "relay", now.rttMs),
    onTransportUpgraded: keyframe,
    onRelayFallback: keyframe,
    onDisconnected: () => {
      stop();
      events.onLost();
    },
    onControlEvent: (event) => {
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
  const stop = () => {
    decoder.close();
    last?.close();
    last = null;
    for (const found of waiting.values()) {
      clearTimeout(found.timer);
      found.done({ ok: false, error: "" });
    }
    waiting.clear();
    const gone = { type: "term_close", state: 3 };
    for (const tell of [...uploads.values(), ...downloads.values(), ...terminals.values()]) tell(gone);
  };

  try {
    await client.connect({ ticket: offer.ticket, pin: offer.pin, relayUrl: relay.url, relayAuthToken: relay.token });
  } catch (error) {
    client.close();
    stop();
    throw error;
  }
  quality();
  client.sendControl({ type: "start_session", bundle_id: DESKTOP.bundle, window_id: DESKTOP.window, max_fps: 60, codec: hevc ? 2 : 1 });

  const mouse = (x: number, y: number, event_type: number, button = 0, click_count = 0) =>
    client.sendControl({ type: "mouse", window_id: DESKTOP.window, x, y, event_type, button, click_count, modifiers: 0 });
  const ask = (payload: Record<string, unknown>) =>
    new Promise<Record<string, unknown>>((resolve, reject) => {
      const id = next++;
      const done = (reply: Reply) => (reply.ok ? resolve(reply.result_json ?? {}) : reject(new RemoteFailure(reply.error ?? "")));
      waiting.set(id, { done, timer: setTimeout(() => (waiting.delete(id), done({ ok: false })), FS_TIMEOUT_MS) });
      client.sendControl({ type: "fs_req", req_id: id, ...payload });
    });
  let separator = "\\";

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
      separator = String(found.path_separator || "\\");
      const roots = (found.roots as { label: string; path: string }[] | undefined) ?? [];
      return { ...FOLDER_ROOT, separator, entries: roots.map((root) => ({ name: root.label, path: root.path, is_dir: true, size: 0, modified_ms: 0 })) };
    },
    list: async (path) => {
      const found = await ask({ op: "list_dir", path, show_hidden: false });
      const entries = ((found.entries as Entry[] | undefined) ?? []).slice().sort((a, b) => Number(b.is_dir) - Number(a.is_dir) || a.name.localeCompare(b.name));
      return { path: String(found.path || path), parent: String(found.parent_path ?? ""), separator, entries };
    },
    makeFolder: async (path) => void (await ask({ op: "mkdir", path })),
    rename: async (from_path, to_path) => void (await ask({ op: "rename", from_path, to_path })),
    remove: async (path, recursive) => void (await ask({ op: "delete", path, recursive })),
    upload: (path, file, progress) =>
      new Promise((resolve, reject) => {
        const id = `up-${crypto.randomUUID()}`;
        // state：0 完成、3 失败，其余在传
        const settle = (event: Control) => {
          if (event.state === 0) resolve();
          else if (event.state === 3) reject(new RemoteFailure(String(event.error ?? "")));
          else return void progress(Number(event.transferred_bytes ?? 0) / Math.max(1, file.size));
          uploads.delete(id);
        };
        uploads.set(id, settle);
        client.sendFileTransfer(id, path, file).catch((error: unknown) => {
          reportCaught(error, "remote");
          settle({ type: "", state: 3 });
        });
      }),
    download: async (path, progress) => {
      const id = `dl-${crypto.randomUUID()}`;
      const parts: Uint8Array<ArrayBuffer>[] = [];
      let got = 0;
      const whole = new Promise<Blob>((resolve, reject) => {
        downloads.set(id, (event) => {
          if (event.state === 3) return reject(new RemoteFailure(String(event.error ?? "")));
          const piece = toBytes(String(event.data_b64 ?? ""));
          parts.push(piece);
          got += piece.length;
          progress(got / Math.max(1, Number(event.total_bytes ?? 0)));
          if (event.done) resolve(new Blob(parts));
        });
      });
      try {
        return (await Promise.all([whole, ask({ op: "download", transfer_id: id, path, offset: 0 })]))[0];
      } finally {
        downloads.delete(id);
      }
    },
    terminal: (cols, rows, output, closed) =>
      new Promise((resolve, reject) => {
        const term_id = next++;
        const encoder = new TextEncoder();
        terminals.set(term_id, (event) => {
          if (event.type === "term_open_resp") {
            if (!event.ok) {
              terminals.delete(term_id);
              return reject(new RemoteFailure(String(event.error ?? "")));
            }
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
          closed();
        });
        client.sendControl({ type: "term_open", term_id, cols, rows, shell: "", cwd: "" });
      }),
    close: () => {
      client.close();
      stop();
    },
  };
}
