// 远程控制：键盘、鼠标、打的字在「中转 / 直连」换路时不乱、不卡着（D-259）。
// 同一条路上先发的先到，两条路之间不保：换到直连的那一刻，还在中转路上的「按下」会落在走直连的「松开」后面，对方的 Ctrl、鼠标就一直按着，
// 打的字也会前后颠倒。直连断掉时，最后那几下到没到不知道，松开、抬起可能就丢在里面。
type Control = Record<string, unknown> & { type: string };
type Client = { sendControl: (one: Control) => void; sendRelay: (one: Control) => void };

/** 中转上这么久没发过东西，早到齐了，不用等。 */
const RECENT_MS = 5000;
/** 问了没回话，最多排这么久。 */
const WAIT_MS = 1500;
const PRESS = 1, RELEASE = 2, DRAG = 3; // 鼠标的 event_type

export class Road {
  private direct = false;
  private waiting: Control[] | null = null;
  private asked = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private relayed = -Infinity;
  /** 走直连发出去、还没得到确认的键与鼠标键。 */
  private unsure: { one: Control; at: number }[] = [];
  /** 最后一下鼠标键：是按下就说明人还按着。 */
  private button: Control | undefined;

  constructor(private client: Client, private id: () => number) {}

  send = (one: Control) => {
    if (this.waiting) return void this.waiting.push(one);
    const button = one.type === "mouse" && (one.event_type === PRESS || one.event_type === RELEASE);
    if (button) this.button = one;
    if (!this.direct) this.relayed = performance.now();
    else if (button || one.type === "key") this.unsure.push({ one, at: performance.now() * 1000 });
    this.client.sendControl(one);
  };

  /** 换到直连了：先经中转问一声（随便问一句文件的事，要的只是它按次序回话），它回了话，前面走中转的就都到了。 */
  upgraded() {
    this.direct = true;
    if (this.waiting || performance.now() - this.relayed > RECENT_MS) return;
    this.waiting = [];
    this.asked = this.id();
    this.timer = setTimeout(() => this.open(), WAIT_MS);
    this.client.sendRelay({ type: "fs_req", req_id: this.asked, op: "stat", path: "" });
  }

  /** 对方答了哪一问。 */
  answered(id: number) {
    if (this.waiting && id === this.asked) this.open();
  }

  /** 直连上问的那一声（每 2 秒一次）有回音：那以前发的都到了。`sentUs` 是问的时刻。 */
  confirmed(sentUs: number) {
    this.unsure = this.unsure.filter(({ at }) => at > sentUs - 1); // 问的时刻是取整过的
  }

  /** 退回中转：没确认的键都再松一次，抬起也再抬一次；多松一次没有害处。人还按着的鼠标键不动。 */
  fell() {
    this.direct = false;
    const unsure = this.unsure.map(({ one }) => one);
    this.unsure = [];
    const ups = new Map(unsure.filter((one) => one.type === "key").map((one) => [`${one.key_code}/${one.modifiers}`, { ...one, is_down: false }]));
    ups.forEach((up) => this.send(up));
    if (this.button?.event_type === RELEASE && unsure.includes(this.button)) {
      // 对方只在光标此刻的位置抬，不看坐标；最后几下移动多半也丢了，先移过去，拖着的东西才不会放错地方
      this.send({ ...this.button, event_type: DRAG });
      this.send(this.button);
    }
    this.open();
  }

  close() {
    clearTimeout(this.timer);
    this.waiting = null;
  }

  private open() {
    clearTimeout(this.timer);
    const held = this.waiting ?? [];
    this.waiting = null;
    held.forEach(this.send);
  }
}
