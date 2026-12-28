// 在 CC 桌面版里看另一台电脑的画面（ADR-030）：它的网页内核没有 H.264 解码器，由桌面版用 Windows 自带的解。
// 经桥要一条只给这一页、只用一次的本机通道（companion remote_control/viewer.py）：压缩的画面送过去，解好的一张张送回来。
import { desktop } from "@/lib/desktop";
import { ConnectError } from "@/lib/remote";

/** 送过去还没被收走的超过这么多：丢到下一个关键帧，不让画面越来越晚。 */
const BEHIND = 2_000_000, CAUGHT_UP = 500_000;
/** 本机通道这么久还没好就当没有画面：对方的电脑已经在等着连。 */
const OPEN_MS = 10_000;
const KEYFRAME = 1, HEAD = 16, SIZES_MAX = 96;
/** NV12 的颜色按哪套换算：桌面版在第一张之前说（范围变了再说一次），没说按 16–235 的来。 */
const COLORS: Record<string, VideoColorSpaceInit> = {
  "nv12:bt709": { matrix: "bt709", primaries: "bt709", transfer: "bt709", fullRange: false },
  "nv12:bt709:full": { matrix: "bt709", primaries: "bt709", transfer: "bt709", fullRange: true },
};

type Shown = (window: number, frame: VideoFrame, meta: { logicalWidth: number; logicalHeight: number }) => void;

/** 开通道并连上。开不了抛 ConnectError：没有解码器说 no_media，别的当没有画面。 */
export async function openView(ms = OPEN_MS): Promise<WebSocket> {
  let late: ReturnType<typeof setTimeout> | undefined, given = false;
  const opening = open();
  // 到点以后才开好的：没人用了，关掉（桌面版随即放掉解码器）
  void opening.then((socket) => given && socket.close(), () => undefined);
  try {
    return await Promise.race([opening, new Promise<never>((_resolve, reject) => {
      late = setTimeout(() => {
        given = true;
        reject(new ConnectError("no_picture"));
      }, ms);
    })]);
  } finally {
    clearTimeout(late);
  }
}

async function open(): Promise<WebSocket> {
  const opened = (await (await desktop())?.call("remote_view_open")) as { ok: boolean; url?: string; code?: string } | undefined;
  if (!opened?.ok || !opened.url) throw new ConnectError(opened?.code === "no_media" ? "no_media" : "no_picture");
  const socket = new WebSocket(opened.url);
  socket.binaryType = "arraybuffer";
  await new Promise<void>((resolve, reject) => {
    socket.onopen = () => resolve();
    socket.onclose = () => reject(new ConnectError("no_picture"));
  });
  return socket;
}

/** 在 CC 里看画面的几档（老办公机也要用得动）：开始每秒 30 张、不缩小；这台忙不过来就先缩到最长边 1280，再降到 15 张。 */
export const VIEW_STEPS = [{ fps: 30, edge: 0 }, { fps: 30, edge: 1280 }, { fps: 15, edge: 1280 }] as const;

/** 与 vendor 的 WindowVideoDecoder 同样用法。 */
export class DesktopVideoDecoder {
  /** 每一帧的逻辑大小（点按坐标按它算），按时间戳对上送回来的那张。 */
  private sizes = new Map<number, { logicalWidth: number; logicalHeight: number }>();
  private dropping = false;
  private closed = false;
  private colors = COLORS["nv12:bt709"];

  constructor(private socket: WebSocket, private window: number, private onFrame: Shown, private needKeyframe: () => void, private onFailed: () => void, private onSlow: () => void) {
    socket.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
      if (this.closed) return;
      if (typeof data !== "string") return this.show(data);
      if (data === "keyframe") this.needKeyframe();
      else if (data === "slow") this.onSlow();
      else if (data === "failed") this.fail();
      else if (COLORS[data]) this.colors = COLORS[data];
    };
    socket.onclose = () => this.fail();
    // 说一声收得下 NV12：一张只有 BGRX 的八分之三大（D-208）。老桌面版不认这个词，照旧送 BGRX
    if (socket.readyState === WebSocket.OPEN) socket.send("nv12");
    else queueMicrotask(() => this.fail()); // 开好到接手之间就断了
  }

  decodePacket(_codec: number, flags: number, at: number, width: number, height: number, payload: Uint8Array): void {
    if (this.closed || this.socket.readyState !== WebSocket.OPEN) return;
    const waiting = this.socket.bufferedAmount;
    if (waiting > BEHIND && !this.dropping) {
      this.dropping = true;
      this.needKeyframe();
    }
    if (this.dropping && !(flags & KEYFRAME && waiting < CAUGHT_UP)) return;
    this.dropping = false;
    if (this.sizes.size >= SIZES_MAX) this.sizes.delete(this.sizes.keys().next().value!);
    this.sizes.set(at, { logicalWidth: width / 2, logicalHeight: height / 2 });
    const packet = new Uint8Array(8 + payload.length);
    new DataView(packet.buffer).setBigUint64(0, BigInt(at), true);
    packet.set(payload, 8);
    this.socket.send(packet);
  }

  close(): void {
    this.closed = true;
    this.socket.close();
  }

  private show(data: ArrayBuffer): void {
    const head = new DataView(data);
    const codedWidth = head.getUint32(0, true), codedHeight = head.getUint32(4, true), timestamp = Number(head.getBigUint64(8, true));
    const size = this.sizes.get(timestamp) ?? { logicalWidth: 0, logicalHeight: 0 };
    for (const at of this.sizes.keys()) if (at <= timestamp) this.sizes.delete(at);
    // 收到就要下一张，路上的那段时间不白等；这里一张一张收，画得慢时最多多压一张。看不见时等看得见再要
    if (document.visibilityState === "visible") this.next();
    else requestAnimationFrame(this.next);
    const pixels = new Uint8Array(data, HEAD), whole = pixels.length === codedWidth * codedHeight * 4;
    this.onFrame(this.window, new VideoFrame(pixels, { format: whole ? "BGRX" : "NV12", codedWidth, codedHeight, timestamp, ...(whole ? {} : { colorSpace: this.colors }) }), size);
  }

  private next = () => void (this.socket.readyState === WebSocket.OPEN && this.socket.send("next"));

  private fail(): void {
    if (this.closed) return;
    this.close();
    this.onFailed();
  }
}
