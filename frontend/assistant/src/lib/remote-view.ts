// 在 CC 桌面版里看另一台电脑的画面（ADR-030）：它的网页内核没有 H.264 解码器，由桌面版用 Windows 自带的解。
// 经桥要一条只给这一页、只用一次的本机通道（companion remote_control/viewer.py）：压缩的画面送过去，解好的一张张送回来。
// 新桌面版另给一条只收画面的路（D-208）：网页内核收 WebSocket 大块数据慢，换成一直不结束的一次 fetch 快约一半，且只送变了的几行。
import { reportCaught, withReport } from "@/lib/caught";
import { desktop } from "@/lib/desktop";
import { ConnectError } from "@/lib/remote";

/** 送过去还没被收走的超过这么多：丢到下一个关键帧，不让画面越来越晚。 */
const BEHIND = 2_000_000, CAUGHT_UP = 500_000;
/** 本机通道这么久还没好就当没有画面：对方的电脑已经在等着连。 */
const OPEN_MS = 10_000;
/** 画面那条路这么久没接上就不用它，全走 WebSocket。 */
const PICTURES_MS = 1500;
const KEYFRAME = 1, HEAD = 16, SIZES_MAX = 96;
/** 画面那条路上每张前面的头：宽、高、时间戳、从第几行起、几行、颜色（NV12_COLORS 第几种）。 */
const PICTURE_HEAD = 28;
/** NV12 的颜色按哪套换算：桌面版在第一张之前说（范围变了再说一次），没说按 16–235 的来。 */
const COLORS: Record<string, VideoColorSpaceInit> = {
  "nv12:bt709": { matrix: "bt709", primaries: "bt709", transfer: "bt709", fullRange: false },
  "nv12:bt709:full": { matrix: "bt709", primaries: "bt709", transfer: "bt709", fullRange: true },
};

const NV12_COLORS = [COLORS["nv12:bt709"], COLORS["nv12:bt709:full"]];

type Pictures = ReadableStreamBYOBReader;
export type View = { socket: WebSocket; pictures: Pictures | null };
const letGo = ({ socket, pictures }: View) => {
  void pictures?.cancel().catch(withReport(undefined, "remote"));
  socket.close();
};

type Shown = (window: number, frame: VideoFrame, meta: { logicalWidth: number; logicalHeight: number }) => void;

/** 开通道并连上。开不了抛 ConnectError：没有解码器说 no_media，别的当没有画面。 */
export async function openView(ms = OPEN_MS): Promise<View> {
  let late: ReturnType<typeof setTimeout> | undefined, given = false;
  const opening = open();
  // 到点以后才开好的：没人用了，关掉（桌面版随即放掉解码器）
  void opening.then((view) => given && letGo(view), () => undefined);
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

/** 接上画面那条路；接不上回 null，不算出错。 */
async function openPictures(url: string): Promise<Pictures | null> {
  const stop = new AbortController(), late = setTimeout(() => stop.abort(), PICTURES_MS);
  try {
    const answer = await fetch(url, { signal: stop.signal, cache: "no-store", credentials: "omit" });
    return answer.ok && answer.body ? answer.body.getReader({ mode: "byob" }) : null;
  } catch (error) {
    reportCaught(error, "remote"); // 画面照旧有，只是慢；等太久自己放弃的（AbortError）那边不记
    return null;
  } finally {
    clearTimeout(late);
  }
}

async function open(): Promise<View> {
  const opened = (await (await desktop())?.call("remote_view_open")) as { ok: boolean; url?: string; pictures?: string; code?: string } | undefined;
  if (!opened?.ok || !opened.url) throw new ConnectError(opened?.code === "no_media" ? "no_media" : "no_picture");
  // 先接画面那条：桌面版等 WebSocket 接上就开始，那时要已经知道有没有它
  const pictures = opened.pictures ? await openPictures(opened.pictures) : null;
  const socket = new WebSocket(opened.url);
  socket.binaryType = "arraybuffer";
  await new Promise<void>((resolve, reject) => {
    socket.onopen = () => resolve();
    socket.onclose = () => {
      letGo({ socket, pictures });
      reject(new ConnectError("no_picture"));
    };
  });
  return { socket, pictures };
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

  private socket: WebSocket;

  constructor(private view: View, private window: number, private onFrame: Shown, private needKeyframe: () => void, private onFailed: () => void, private onSlow: () => void) {
    const { socket, pictures } = view;
    this.socket = socket;
    if (pictures) void this.receive(pictures).finally(() => this.fail());
    socket.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
      if (this.closed) return;
      if (typeof data !== "string") return this.whole(data);
      if (data === "keyframe") this.needKeyframe();
      else if (data === "slow") this.onSlow();
      else if (data === "failed") this.fail();
      else if (COLORS[data]) this.colors = COLORS[data];
    };
    socket.onclose = () => this.fail();
    // 说一声收得下 NV12：一张只有 BGRX 的八分之三大（D-208）。老桌面版不认这个词，照旧送 BGRX
    if (socket.readyState === WebSocket.OPEN) {
      socket.send("nv12");
      if (pictures) socket.send("pictures"); // 真拿到了那条路才说：等不及放弃了的，桌面版不会往里送
    } else queueMicrotask(() => this.fail()); // 开好到接手之间就断了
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
    letGo(this.view);
  }

  /** 画面那条路：直接读进上一张的内存里，没变的行留着。对方关了就回来。 */
  private async receive(from: Pictures): Promise<void> {
    /** 把 `into` 从 `at` 起的 `size` 个字节读满；读的时候内存归它，读完换回来。读完了（断了）回 null。 */
    const fill = async (into: ArrayBuffer, at: number, size: number): Promise<ArrayBuffer | null> => {
      for (const end = at + size; at < end; ) {
        const { value, done } = await from.read(new Uint8Array(into, at, end - at)).catch(withReport({ value: undefined, done: true }, "remote")); // 断了：当作读完，由 fail 收尾
        if (done || !value) return null;
        into = value.buffer;
        at += value.byteLength;
      }
      return into;
    };
    let head: ArrayBuffer | null = new ArrayBuffer(PICTURE_HEAD), pixels: ArrayBuffer | null = new ArrayBuffer(0);
    while (!this.closed) {
      head = await fill(head, 0, PICTURE_HEAD);
      if (!head) return;
      const read = new DataView(head);
      const width = read.getUint32(0, true), height = read.getUint32(4, true), at = Number(read.getBigUint64(8, true));
      const first = read.getUint32(16, true), rows = read.getUint32(20, true), colors = NV12_COLORS[read.getUint32(24, true)];
      if (pixels.byteLength !== width * height * 1.5) pixels = new ArrayBuffer(width * height * 1.5);
      pixels = await fill(pixels, first * width, rows * width);
      pixels = pixels && (await fill(pixels, width * height + (first * width) / 2, (rows * width) / 2));
      if (!pixels || this.closed) return;
      this.show(new Uint8Array(pixels), "NV12", width, height, at, colors);
    }
  }

  private whole(data: ArrayBuffer): void {
    const head = new DataView(data), pixels = new Uint8Array(data, HEAD);
    const codedWidth = head.getUint32(0, true), codedHeight = head.getUint32(4, true), whole = pixels.length === codedWidth * codedHeight * 4;
    this.show(pixels, whole ? "BGRX" : "NV12", codedWidth, codedHeight, Number(head.getBigUint64(8, true)), whole ? undefined : this.colors);
  }

  private show(pixels: Uint8Array<ArrayBuffer>, format: "BGRX" | "NV12", codedWidth: number, codedHeight: number, timestamp: number, colorSpace?: VideoColorSpaceInit): void {
    const size = this.sizes.get(timestamp) ?? { logicalWidth: 0, logicalHeight: 0 };
    for (const at of this.sizes.keys()) if (at <= timestamp) this.sizes.delete(at);
    // 收到就要下一张，路上的那段时间不白等；这里一张一张收，画得慢时最多多压一两张。看不见时等看得见再要
    if (document.visibilityState === "visible") this.next();
    else requestAnimationFrame(this.next);
    this.onFrame(this.window, new VideoFrame(pixels, { format, codedWidth, codedHeight, timestamp, ...(colorSpace && { colorSpace }) }), size);
  }

  private next = () => void (this.socket.readyState === WebSocket.OPEN && this.socket.send("next"));

  private fail(): void {
    if (this.closed) return;
    this.close();
    this.onFailed();
  }
}
