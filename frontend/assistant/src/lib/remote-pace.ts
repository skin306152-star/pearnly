// 远程控制该不该花流量（用户 12-27：用完没退出、一直放着，流量会不会一直刷；不按人、按次、按时长限制）：只看有没有人在看、有没有人在动。
//   看不见（切后台、锁屏、被文件或终端整块盖住）→ 画面马上停，连接留着，传着的文件不断；回来马上接上
//   看得见、STILL_MS 没人碰                      → 画面降到每秒 1 帧，也不再拦着手机自己熄屏；一碰马上全速
//   看得见、END_MS 没人碰 / 看不见 HIDDEN_END_MS → 断开，电脑那边随即停下；点一下（或切回来）自己连上，不用重扫码
// 传着文件、终端还在出字的不算没人用，不断开。阈值的依据写在 docs/work/2026-12-27-cc-remote-评估.md 第 25 节。
export const STILL_MS = 5 * 60_000, END_MS = 30 * 60_000, HIDDEN_END_MS = 5 * 60_000;
const LOOK_MS = 5000;

export type Pace = "full" | "still" | "paused";

export class Pacer {
  private used: number;
  private hiddenSince = 0;
  private covered = false;
  private pace: Pace = "full";
  private timer: ReturnType<typeof setInterval>;

  constructor(private env: {
    set: (pace: Pace) => void;
    /** 文件传着没有。 */
    busy: () => boolean;
    end: () => void;
    visible?: () => boolean;
    now?: () => number;
  }) {
    this.used = this.now();
    this.timer = setInterval(this.look, LOOK_MS);
    globalThis.document?.addEventListener("visibilitychange", this.look);
  }
  private now = () => (this.env.now ?? Date.now)();
  private seen = () => (this.env.visible ?? (() => document.visibilityState === "visible"))();

  /** 手指碰了、键盘打了、终端出字了。 */
  touch = () => {
    this.used = this.now();
    if (this.pace === "still") this.look();
  };
  /** 画面被文件、终端整块盖住了没有。 */
  cover(covered: boolean) {
    this.covered = covered;
    this.look();
  }
  look = () => {
    const now = this.now();
    if (this.seen()) {
      // 刚回来就是有人在用
      if (this.hiddenSince) this.used = now;
      this.hiddenSince = 0;
    } else this.hiddenSince ||= now;
    if (this.env.busy()) this.used = now;
    const next: Pace = this.hiddenSince || this.covered ? "paused" : now - this.used >= STILL_MS ? "still" : "full";
    if (next !== this.pace) this.env.set((this.pace = next));
    if (this.env.busy()) return;
    if (this.hiddenSince ? now - this.hiddenSince >= HIDDEN_END_MS && now - this.used >= HIDDEN_END_MS : now - this.used >= END_MS) this.env.end();
  };
  stop() {
    clearInterval(this.timer);
    globalThis.document?.removeEventListener("visibilitychange", this.look);
  }
}
