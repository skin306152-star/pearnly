// 远程控制里传文件（ADR-030）：一件一件传，一段一段传。文件面板关了照样传；连接断了等重连后从断的地方接着，
// 失败了留在列表里，点重试也从断的地方接着，不用重选文件。
// 选好的文件马上进列表：手机去选文件、拍照时连接会断，回来那一刻多半还没接上，等接回来再问电脑有没有同名的、接着传（D-215）。
// 上传在电脑上先写成旁边的半截文件，写齐才换成正式名字，所以替换原文件时不会把它写坏一半。
import { rc, t } from "@/i18n";
import { reportCaught } from "./caught";
import { type Entry, LinkLost, NotYet, PART, phoneFileChanged, RemoteFailure, type RemoteLink, unexpected } from "./remote-link";

/** held：刚选好，还没问过电脑有没有同名的；asking：有同名的，等人定换不换。 */
export type TransferState = "held" | "asking" | "waiting" | "moving" | "paused" | "failed" | "done";
export type Transfer = { id: string; kind: "up" | "down"; name: string; path: string; size: number; done: number; state: TransferState; problem: string };
type Job = Transfer & { file?: File; /** 问过没有同名的，或人说了换掉 */ cleared?: boolean; replacing?: boolean; parts: Blob[]; restarts: number; /** 电脑说过真大小了 */ sized?: boolean; /** 最后一段送过了 */ ending?: boolean; /** 还在路上的几段的编号 */ pieces: Set<string>; stopped: boolean; onDone?: (replaced: boolean) => void; saved?: Blob };

const RESTARTS = 2;

/** 在路上的一段：从哪开始、多长、什么时候送的。取回来的那边另记收到的字节与电脑说的总大小。 */
type Flight = { id: string; at: number; size: number; since: number; /** 送过第二次了 */ again: boolean; /** 被退回过，还没写成 */ refused: boolean; chunks: Uint8Array<ArrayBuffer>[]; got: number; total: number; /** 到没到，没到是为什么；轮到它时才看 */ landed: Promise<PromiseSettledResult<void>> };

/** 直连时同时有几段在路上。鼠标、键盘和文件走同一条通道，在路上的越多，操作越迟钝：看一段来回多久，快就多放一段，慢就少放。 */
const LANES = 4;
class Lanes {
  /** 一段来回不到 `fast` 毫秒就多放，超过 `slow` 就少放。 */
  constructor(private fast: number, private slow: number) {}
  private many = 1;
  private most = LANES;
  /** 线路快：一段可以大一些。 */
  quick = false;
  open = (link: RemoteLink, flying: number) => !flying || (flying < this.many && link.direct());
  landed(ms: number) {
    if (ms < this.fast) {
      this.quick = true;
      this.many = Math.min(this.most, this.many + 1);
    } else if (ms > this.slow) {
      if (this.many === 1) this.quick = false;
      this.many = Math.max(1, this.many - 1);
    }
  }
  /** 电脑写得没有送得快，后一段抢了先：这条连接上少放一段。 */
  early() {
    this.most = Math.max(2, this.most - 1);
    this.many = Math.min(this.many, this.most);
  }
}
/** 组件说前面的还没写到这里（companion/remote-host/direct_files.rs）：这一段没写，等前面的写完再送就行。 */
const tooEarly = (error: unknown) => error instanceof NotYet || (error instanceof RemoteFailure && error.message === "the partial file is too short");

// Windows 的错误号 → 说哪一句（rc.fileFail 的键）
const WINDOWS_ERRORS: Record<string, keyof typeof rc.fileFail> = { 2: "gone", 3: "gone", 5: "noAccess", 32: "inUse", 33: "inUse", 39: "noSpace", 80: "exists", 112: "noSpace", 145: "notEmpty", 183: "exists" };

/** 电脑给的原因说成一句话；认不出的只说通用一句，不把英文原文给人看。 */
export function failureText(error: unknown): string {
  if (error instanceof LinkLost) return rc.reason.lost;
  if (phoneFileChanged(error)) return rc.fileFail.changed;
  if (!(error instanceof RemoteFailure)) return t("somethingWrong");
  // 换掉的那个文件正开着：Windows 报的是「拒绝访问」
  if (/^rename failed.*os error 5\b/.test(error.message)) return rc.fileFail.inUse;
  const number = /os error (\d+)/.exec(error.message)?.[1] ?? "";
  if (WINDOWS_ERRORS[number]) return rc.fileFail[WINDOWS_ERRORS[number]];
  if (error.message) console.debug("[cc] remote computer said:", error.message);
  return t("somethingWrong");
}

/** 存到手机：交给浏览器下载。 */
function save(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export class Transfers {
  private jobs: Job[] = [];
  private shown: Transfer[] = [];
  private link: RemoteLink | null = null;
  private running = false;
  private checking = false;
  private lanes = this.fresh();
  private listeners = new Set<() => void>();

  /** 往电脑送的和鼠标键盘挤一个方向，放得紧一些；取回来的只和画面挤。 */
  private fresh() {
    return { up: new Lanes(100, 200), down: new Lanes(200, 400) };
  }
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  list = () => this.shown;
  /** 还有没传完的（退出时要先问一次）。 */
  busy = () => this.jobs.some((job) => job.state === "held" || job.state === "waiting" || job.state === "moving" || job.state === "paused");

  /** 连上了（或断了，给 null）。 */
  use(link: RemoteLink | null) {
    this.link = link;
    this.lanes = this.fresh(); // 换了一条线路，从头试
    this.go();
  }
  upload(path: string, file: File, onDone: (replaced: boolean) => void) {
    this.add({ kind: "up", name: file.name, path, size: file.size, file, onDone, state: "held" });
  }
  download(path: string, name: string, size: number) {
    this.add({ kind: "down", name, path, size });
  }
  retry(id: string) {
    const job = this.jobs.find((one) => one.id === id);
    // 失败以后同名的可能已经有了（后一张先传成了）：没说过换掉的，重试也先问
    if (job) this.change(id, { state: job.kind === "up" && !job.replacing ? "held" : "waiting", cleared: job.replacing, problem: "", restarts: 0 });
    this.go();
  }
  /** 有同名的，人说换掉。 */
  replace(id: string) {
    this.change(id, { state: "waiting", cleared: true, replacing: true });
    this.go();
  }
  /** 取消，或把传完、失败的从列表里去掉。上传留在电脑上的半截文件一起删。 */
  remove(id: string) {
    const job = this.jobs.find((one) => one.id === id);
    if (!job) return;
    job.stopped = true;
    this.jobs = this.jobs.filter((one) => one !== job);
    if (job.state === "moving") job.pieces.forEach((id) => this.link?.stopTransfer(id)); // 正在传的那段停下以后由 run 清半截文件
    else if (job.state !== "done") this.clean(job);
    this.tell();
    void this.check();
  }
  saveAgain(id: string) {
    const job = this.jobs.find((one) => one.id === id);
    if (job?.saved) save(job.saved, job.name);
  }

  private add(job: Pick<Job, "kind" | "name" | "path" | "size"> & Partial<Job>) {
    this.jobs.push({ id: crypto.randomUUID(), done: 0, state: "waiting", problem: "", parts: [], restarts: 0, pieces: new Set(), stopped: false, ...job });
    this.tell();
    this.go();
  }
  private go() {
    void this.check();
    void this.run();
  }
  private change(id: string, values: Partial<Job>) {
    const job = this.jobs.find((one) => one.id === id);
    if (job) Object.assign(job, values);
    this.tell();
  }
  private toldAt = 0;
  private moved(job: Job, done: number) {
    job.done = done;
    if (Date.now() - this.toldAt < 100) return; // 局域网里一秒几百段，界面一秒刷十次就够
    this.toldAt = Date.now();
    this.tell();
  }
  private tell() {
    this.shown = this.jobs.map(({ id, kind, name, path, size, done, state, problem }) => ({ id, kind, name, path, size, done, state, problem }));
    this.listeners.forEach((listener) => listener());
  }
  private clean(job: Job) {
    if (job.kind === "up" && job.done) void this.link?.remove(job.path + PART, false).catch((error: unknown) => {
      if (unexpected(error)) reportCaught(error, "remote"); // 半截文件可能还没建出来
    });
  }

  /** 刚选好的逐个问电脑：没有同名的排队传，有的等人定。不排在正在传的后面。 */
  private async check() {
    if (this.checking) return;
    this.checking = true;
    try {
      for (;;) {
        const link = this.link;
        // 同名的两张（苹果手机拍的都叫 image.jpg）：前一张传完再问，不让后一张悄悄盖掉前一张
        const job = this.jobs.find((one) => one.state === "held" && !this.jobs.some((other) => other.cleared && other.path.toLowerCase() === one.path.toLowerCase() && other.state !== "done" && other.state !== "failed"));
        if (!link || !job) return;
        let there: Entry | null;
        try {
          there = await link.stat(job.path);
        } catch (error) {
          if (unexpected(error)) reportCaught(error, "remote");
          if (error instanceof LinkLost) {
            if (this.link === link) this.link = null; // 还是 held：等新的那条连上再问
          } else if (!(error instanceof RemoteFailure && !error.message && job.restarts++ < RESTARTS)) this.change(job.id, { state: "failed", problem: failureText(error) });
          continue;
        }
        job.restarts = 0;
        if (there?.is_dir) this.change(job.id, { state: "failed", problem: rc.fileFail.exists });
        else if (there) this.change(job.id, { state: "asking" });
        else {
          this.change(job.id, { state: "waiting", cleared: true });
          void this.run();
        }
      }
    } finally {
      this.checking = false;
    }
  }

  private async run() {
    if (this.running) return;
    this.running = true;
    try {
      for (;;) {
        const link = this.link;
        const job = this.jobs.find((one) => one.state === "paused") ?? this.jobs.find((one) => one.state === "waiting");
        if (!link || !job) return;
        this.change(job.id, { state: "moving" });
        try {
          await (job.kind === "up" ? this.send(job, link) : this.fetch(job, link));
          this.change(job.id, { state: "done", done: job.size });
          job.onDone?.(!!job.replacing);
        } catch (error) {
          if (unexpected(error)) reportCaught(error, "remote");
          if (job.stopped) this.clean(job);
          else if (error instanceof LinkLost) {
            this.change(job.id, { state: "paused" });
            if (this.link === link) this.link = null; // 等新的那条连上再接着
          } else if (error instanceof RemoteFailure && !error.message && job.restarts++ < RESTARTS) {
            this.change(job.id, { state: "paused" }); // 这一段没有回音：从断的地方再试，不马上让人来点
          } else this.change(job.id, { state: "failed", problem: failureText(error) });
        }
        void this.check(); // 同名的后一张在等这一件
      }
    } finally {
      this.running = false;
    }
  }

  /** 一段一段传，直连时几段同时在路上（一次一段的话，时间大半花在等回音上，D-224）。回音按次序认：前面的齐了才算后面的。
   *  组件收到几段各写各的，后一段先轮到会说「前面还不够长」、什么也没写：等前面的写完再送一次。
   *  送上去的第一段、最后一段单独走，旁边不许有别的：第一段清空上次留下的半截，最后一段把半截改成正式文件。和别的段抢了先，
   *  就会往旧的半截里写，或把没写齐的改成正式文件。
   *  `land` 收下一段；回 false 就此打住（后面几段作废）。 */
  private async pour(job: Job, link: RemoteLink, from: number, fly: (piece: Flight, behind: boolean) => Promise<void>, land: (piece: Flight) => boolean) {
    const flying: Flight[] = [], lanes = this.lanes[job.kind];
    const launch = (piece: Flight, behind: boolean) => {
      Object.assign(piece, { id: `${job.kind === "up" ? "up" : "dl"}-${crypto.randomUUID()}`, since: performance.now() });
      job.pieces.add(piece.id);
      piece.landed = Promise.allSettled([fly(piece, behind)]).then(([how]) => {
        job.pieces.delete(piece.id);
        if (how.status === "rejected") piece.refused = true;
        return how;
      });
    };
    let next = from, begun = false;
    try {
      for (;;) {
        // 空文件也要送一段。有被退回、还没写成的就先不放新的：新的会抢在它重送之前到，跟着被退回，一段接一段几乎全送两遍（D-241）
        while ((next < job.size || !begun) && !flying.some((piece) => piece.refused) && lanes.open(link, flying.length)) {
          const whole = link.pieceSize(lanes.quick), rest = job.size - next;
          if (job.kind === "up" && flying.length && (flying[0].at === 0 || rest <= whole)) break;
          const piece: Flight = { id: "", at: next, size: rest > 0 || job.kind === "up" ? Math.min(whole, rest) : whole, since: 0, again: false, refused: false, chunks: [], got: 0, total: 0, landed: Promise.resolve({ status: "fulfilled", value: undefined }) };
          launch(piece, flying.length > 0);
          flying.push(piece);
          next += piece.size;
          begun = true;
        }
        const first = flying[0];
        if (!first) return;
        const how = await first.landed;
        if (how.status === "rejected") {
          if (first.again || !tooEarly(how.reason) || job.stopped) throw how.reason;
          if (!(how.reason instanceof NotYet)) lanes.early();
          first.again = true;
          launch(first, false);
          continue;
        }
        flying.shift();
        if (link.direct() && !first.again) lanes.landed(performance.now() - first.since);
        if (!land(first)) return;
        if (job.stopped) throw new RemoteFailure("cancelled");
      }
    } finally {
      // 还在路上的等它们有个结果：不留下没人管的段，接着重传时不会和它们撞上
      await Promise.all(flying.map((piece) => piece.landed));
    }
  }

  private async send(job: Job, link: RemoteLink) {
    // 接着传之前看一眼半截文件还在不在、够不够长；不够就从头，免得中间空一段。比记得的长：断的那一下有几段写好了、回音没到，
    // 从它写到的地方接，不再送一遍（多半已经改走中转，流量按量计）
    if (job.done) {
      const kept = (await link.stat(job.path + PART))?.size ?? 0;
      // 最后一段送过、半截没了、正式文件正好这么大：其实传完了，只是回音丢了
      if (!kept && job.ending && (await link.stat(job.path))?.size === job.size) return;
      if (kept < job.done) job.done = 0;
      else if (kept < job.size) job.done = kept;
    }
    await this.pour(job, link, job.done,
      (piece, behind) => (job.ending = piece.at + piece.size === job.size, link.sendPiece(piece.id, job.path, job.file!.slice(piece.at, piece.at + piece.size), piece.at, job.size, (done) => behind || this.moved(job, done), behind)),
      (piece) => {
        this.change(job.id, { done: piece.at + piece.size }); // 没写齐的不算：断了从这里接着
        return true;
      });
  }

  private async fetch(job: Job, link: RemoteLink) {
    /** 收到的都留着（交给浏览器放磁盘，不占内存），断了从这里接着。 */
    const keep = (piece: Flight) => {
      if (piece.chunks.length) job.parts.push(new Blob(piece.chunks));
      if (job.parts.length > 64) job.parts = [new Blob(job.parts)];
      job.done = piece.at + piece.got;
      piece.chunks = [];
    };
    for (;;) {
      /** 还没认收的几段，按次序；第一段总是紧接着已经收好的。要重新排时清空：迟到的数据不再算数。 */
      let open: Flight[] = [];
      let changed = false;
      try {
        await this.pour(job, link, job.done, async (piece) => {
          open.push(piece);
          piece.total = await link.takePiece(piece.id, job.path, piece.at, piece.size, (bytes) => {
            piece.chunks.push(bytes);
            piece.got += bytes.length;
            if (open[0] === piece) this.moved(job, piece.at + piece.got);
          });
        }, (piece) => {
          open.shift();
          keep(piece);
          if (job.stopped) return true;
          const whole = piece.total === job.size && (piece.got >= piece.size || job.done >= job.size);
          if (!whole) open = [];
          if (piece.total !== job.size) {
            // 电脑上的文件变了：前面取的作废，重新取；一直在变就算了
            changed = !!job.sized || job.done > piece.total;
            Object.assign(job, { size: piece.total, sized: true });
            if (changed) {
              if (++job.restarts > RESTARTS) throw new RemoteFailure("");
              Object.assign(job, { parts: [], done: 0 });
            }
            return false;
          }
          job.sized = true;
          if (whole) return true;
          if (!piece.got && ++job.restarts > RESTARTS) throw new RemoteFailure("");
          return false; // 给得比要的少：后面几段接不上，从这里重新排
        });
      } catch (error) {
        if (open[0]) keep(open[0]);
        throw error;
      }
      if (!changed && job.done >= job.size) {
        job.saved = new Blob(job.parts);
        job.parts = [];
        save(job.saved, job.name);
        return;
      }
    }
  }
}
