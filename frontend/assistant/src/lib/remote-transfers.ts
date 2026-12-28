// 远程控制里传文件（ADR-030）：一件一件传，一段一段传。文件面板关了照样传；连接断了等重连后从断的地方接着，
// 失败了留在列表里，点重试也从断的地方接着，不用重选文件。
// 上传在电脑上先写成旁边的半截文件，写齐才换成正式名字，所以替换原文件时不会把它写坏一半。
import { rc, t } from "@/i18n";
import { reportCaught } from "./caught";
import { LinkLost, PART, phoneFileChanged, RemoteFailure, type RemoteLink, unexpected } from "./remote-link";

export type TransferState = "waiting" | "moving" | "paused" | "failed" | "done";
export type Transfer = { id: string; kind: "up" | "down"; name: string; path: string; size: number; done: number; state: TransferState; problem: string };
type Job = Transfer & { file?: File; parts: Blob[]; restarts: number; /** 电脑说过真大小了 */ sized?: boolean; piece: string; stopped: boolean; onDone?: () => void; saved?: Blob };

const RESTARTS = 2;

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
  private listeners = new Set<() => void>();

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };
  list = () => this.shown;
  /** 还有没传完的（退出时要先问一次）。 */
  busy = () => this.jobs.some((job) => job.state === "waiting" || job.state === "moving" || job.state === "paused");

  /** 连上了（或断了，给 null）。 */
  use(link: RemoteLink | null) {
    this.link = link;
    void this.run();
  }
  upload(path: string, file: File, onDone: () => void) {
    this.add({ kind: "up", name: file.name, path, size: file.size, file, onDone });
  }
  download(path: string, name: string, size: number) {
    this.add({ kind: "down", name, path, size });
  }
  retry(id: string) {
    this.change(id, { state: "waiting", problem: "", restarts: 0 });
    void this.run();
  }
  /** 取消，或把传完、失败的从列表里去掉。上传留在电脑上的半截文件一起删。 */
  remove(id: string) {
    const job = this.jobs.find((one) => one.id === id);
    if (!job) return;
    job.stopped = true;
    this.jobs = this.jobs.filter((one) => one !== job);
    if (job.state === "moving") this.link?.stopTransfer(job.piece); // 正在传的那段停下以后由 run 清半截文件
    else if (job.state !== "done") this.clean(job);
    this.tell();
  }
  saveAgain(id: string) {
    const job = this.jobs.find((one) => one.id === id);
    if (job?.saved) save(job.saved, job.name);
  }

  private add(job: Pick<Job, "kind" | "name" | "path" | "size"> & Partial<Job>) {
    this.jobs.push({ id: crypto.randomUUID(), done: 0, state: "waiting", problem: "", parts: [], restarts: 0, piece: "", stopped: false, ...job });
    this.tell();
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
          job.onDone?.();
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
      }
    } finally {
      this.running = false;
    }
  }

  private async send(job: Job, link: RemoteLink) {
    let at = job.done;
    // 接着传之前看一眼半截文件还在不在、够不够长；不够就从头，免得中间空一段
    if (at && ((await link.stat(job.path + PART))?.size ?? 0) < at) at = 0;
    try {
      do {
        const piece = job.file!.slice(at, at + link.pieceSize());
        job.piece = `up-${crypto.randomUUID()}`;
        await link.sendPiece(job.piece, job.path, piece, at, job.size, (done) => this.moved(job, done));
        at += piece.size;
        this.change(job.id, { done: at });
        if (job.stopped) throw new RemoteFailure("cancelled");
      } while (at < job.size);
    } catch (error) {
      job.done = at; // 这一段没写齐：从这一段的开头重来
      throw error;
    }
  }

  private async fetch(job: Job, link: RemoteLink) {
    for (;;) {
      let chunks: Uint8Array<ArrayBuffer>[] = [];
      job.piece = `dl-${crypto.randomUUID()}`;
      let total: number;
      try {
        total = await link.takePiece(job.piece, job.path, job.done, link.pieceSize(), (bytes) => {
          chunks.push(bytes);
          this.moved(job, job.done + bytes.length);
        });
      } finally {
        // 收到的都留着（交给浏览器放磁盘，不占内存），断了从这里接着
        if (chunks.length) job.parts.push(new Blob(chunks));
        if (job.parts.length > 64) job.parts = [new Blob(job.parts)];
        chunks = [];
      }
      if (job.stopped) throw new RemoteFailure("cancelled");
      if (total !== job.size) {
        // 电脑上的文件变了：前面取的作废，重新取；一直在变就算了
        const changed = job.sized || job.done > total;
        Object.assign(job, { size: total, sized: true });
        if (changed) {
          if (++job.restarts > RESTARTS) throw new RemoteFailure("");
          Object.assign(job, { parts: [], done: 0 });
          continue;
        }
      }
      job.sized = true;
      if (job.done >= job.size) {
        job.saved = new Blob(job.parts);
        job.parts = [];
        save(job.saved, job.name);
        return;
      }
    }
  }
}
