// 远程控制 · 电脑里的文件（控制端，ADR-030）：一层一层进文件夹，上传、下载、新建文件夹、重命名、删除。
// 删除、同名替换先问一次（永久删除，不进回收站），做成了记进这次连接的记录。
// 传文件在 lib/remote-transfers.ts，关了这一块照样传；断线重连时停在原来的文件夹，连上自己重取。
import { ArrowDownIcon, ArrowUpIcon, CheckIcon, FileIcon, FolderIcon, FolderPlusIcon, HardDriveIcon, MoreHorizontalIcon, UploadIcon, XIcon } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useConfirm } from "@/components/remote/confirm";
import { type Naming, NamingDialog } from "@/components/remote/naming";
import { useToast } from "@/components/toast";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { ItemButton, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { Marquee } from "@/components/ui/marquee";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Spinner } from "@/components/ui/spinner";
import { rc, t } from "@/i18n";
import { reportCaught } from "@/lib/caught";
import { type Entry, type Folder, LinkLost, type RemoteLink, unexpected } from "@/lib/remote-link";
import { failureText, type Transfer, type Transfers } from "@/lib/remote-transfers";
import { formatWhen } from "@/lib/when";

const UNITS = ["B", "KB", "MB", "GB", "TB"];
function sizeText(bytes: number): string {
  let value = bytes, unit = 0;
  for (; value >= 1024 && unit < UNITS.length - 1; unit++) value /= 1024;
  return `${unit && value < 10 ? value.toFixed(1) : Math.round(value)} ${UNITS[unit]}`;
}

class NameTaken extends Error {}

export function RemoteFiles({ link, transfers, hidden, onClose, onChange }: {
  /** 断着、正在重连时是 null：看得到原来的列表，点不了。 */
  link: RemoteLink | null; transfers: Transfers; hidden?: boolean; onClose: () => void; onChange: (action: "delete" | "overwrite", path: string) => void;
}) {
  const [folder, setFolder] = useState<Folder | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [unread, setUnread] = useState<string | null>(null);
  const [naming, setNaming] = useState<Naming | null>(null);
  const [ask, question] = useConfirm();
  /** 正在问要不要删除：替换的那一问等它答完，不在手指底下换掉按钮。 */
  const [deciding, setDeciding] = useState(false);
  const { show: tell, node: told } = useToast();
  const picker = useRef<HTMLInputElement>(null);
  const moving = useSyncExternalStore(transfers.subscribe, transfers.list);
  const latest = useRef(0);
  const at = useRef("");
  const list = useRef<HTMLDivElement>(null);
  const seen = useRef(new Map<string, number>()); // 每个文件夹看到哪：点进新的从头看，回到上一层停在原处

  const open = useCallback(async (path: string) => {
    if (!link) return;
    const mine = ++latest.current; // 连点两个文件夹：只认最后点的
    setLoading(true);
    setUnread(null);
    try {
      const found = path ? await link.list(path) : await link.roots();
      if (mine !== latest.current) return;
      if (list.current) seen.current.set(at.current, list.current.scrollTop);
      at.current = found.path;
      setFolder(found);
      setProblem("");
    } catch (e) {
      if (unexpected(e)) reportCaught(e, "remote");
      if (mine !== latest.current || e instanceof LinkLost) return;
      setProblem(failureText(e));
      setUnread(path);
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [link]);
  useEffect(() => void open(at.current), [open]);

  const here = folder?.path ?? "";
  const up = folder?.parent ?? "";
  useLayoutEffect(() => {
    list.current?.scrollTo(0, seen.current.get(here) ?? 0);
  }, [here]);
  const join = (name: string) => (here.endsWith(folder?.separator ?? "\\") ? here + name : here + (folder?.separator ?? "\\") + name);
  /** 做一件、做完重取这个文件夹；没做成回原因。 */
  const attempt = async (work: (link: RemoteLink) => Promise<unknown>): Promise<string> => {
    if (!link) return rc.reason.lost;
    try {
      await work(link);
      await open(here);
      return "";
    } catch (e) {
      if (unexpected(e) && !(e instanceof NameTaken)) reportCaught(e, "remote");
      return e instanceof NameTaken ? rc.fileFail.exists : failureText(e);
    }
  };
  /** 起名字：同一个文件夹里已有这个名字就不做，不然 Windows 会直接盖掉原来那个文件。 */
  const named = async (name: string, before: string, work: (link: RemoteLink) => Promise<unknown>) => {
    if (/[\\/:*?"<>|]/.test(name)) return rc.fileFail.badName;
    return attempt(async (now) => {
      // 问电脑，不看屏幕上的列表：办公室的人可能刚存了一个同名的。只改大小写的是它自己
      if (name.toLowerCase() !== before.toLowerCase() && (await now.stat(join(name)))) throw new NameTaken();
      await work(now);
    });
  };
  const reloading = useRef(() => {});
  reloading.current = () => void open(at.current);
  /** 选好的先收下：这时没连上（去选文件、拍照久了会断）也不用重选，接回来自己接着传。 */
  const picked = (files: File[]) => {
    const folderThen = here;
    for (const file of files) {
      const path = join(file.name);
      transfers.upload(path, file, (replaced) => {
        if (replaced) onChange("overwrite", path);
        if (at.current === folderThen) reloading.current();
      });
    }
  };
  // 电脑里有同名的：一个一个问；没答就断开、收起这一块的，再打开接着问
  const asking = moving.find((item) => item.state === "asking");
  const askingId = hidden || deciding || naming ? undefined : asking?.id, askingName = asking?.name ?? "";
  useEffect(() => {
    if (askingId) ask({ title: rc.overwriteAsk(askingName), action: rc.replace, danger: true, run: () => transfers.replace(askingId), skip: () => transfers.remove(askingId) });
  }, [askingId, askingName, ask, transfers]);
  const fetchFile = (entry: Entry) => transfers.download(entry.path, entry.name, entry.size);
  const erase = (entry: Entry) => {
    setDeciding(true);
    ask({ title: rc.delAsk(entry.name), fact: rc.delForever, action: rc.del, danger: true, skip: () => setDeciding(false), run: async () => {
      setDeciding(false);
      const said = await attempt(async (now) => {
        await now.remove(entry.path, entry.is_dir);
        onChange("delete", entry.path);
      });
      if (said) tell(said);
    } });
  };

  return (
    <section className="cc-remote-panel" aria-label={rc.files} data-slot="cc-remote-files" hidden={hidden}>
      <header className="cc-remote-panel-head">
        <Button variant="ghost" size="icon" disabled={!here || !link} aria-label={rc.up} title={rc.up} onClick={() => void open(up)}><ArrowUpIcon /></Button>
        <h2 className="min-w-0 flex-1"><Marquee className="block">{here || rc.thisPc}</Marquee></h2>
        <Button variant="ghost" size="icon" disabled={!here || !link} aria-label={rc.newFolder} title={rc.newFolder} onClick={() => setNaming({ title: rc.newFolder, value: "", run: (name) => named(name, "", (now) => now.makeFolder(join(name))) })}><FolderPlusIcon /></Button>
        <Button variant="ghost" size="icon" disabled={!here || !link} aria-label={rc.upload} title={rc.upload} onClick={() => picker.current?.click()}><UploadIcon /></Button>
        <Button variant="ghost" size="icon" aria-label={t("close")} onClick={onClose}><XIcon /></Button>
        <input ref={picker} type="file" multiple hidden onChange={(e) => { const files = [...(e.target.files ?? [])]; e.target.value = ""; picked(files); }} />
      </header>
      {!link && <p className="cc-remote-again" role="status"><Spinner />{rc.reconnecting}</p>}
      {!!moving.length && <div className="cc-remote-transfers">{moving.map((item) => <TransferRow key={item.id} item={item} transfers={transfers} />)}</div>}
      {problem && (
        <Alert variant="destructive" className="m-(--cc-space-12) w-auto">
          <AlertDescription className="flex items-center gap-(--cc-space-8)">
            <span className="min-w-0 flex-1">{problem}</span>
            {unread !== null && <Button variant="outline" size="sm" disabled={!link} onClick={() => void open(unread)}>{t("retry")}</Button>}
          </AlertDescription>
        </Alert>
      )}
      <div ref={list} className="cc-remote-panel-body">
        {!folder ? !problem && [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-(--cc-remote-row-h)" />) : !folder.entries.length ? <p className="cc-empty-line">{rc.folderEmpty}</p> : (
          <ItemGroup aria-busy={loading}>
            {folder.entries.map((entry) => (
              <div key={entry.path} role="listitem" className="cc-remote-row">
                <ItemButton size="sm" disabled={!link} onClick={() => void (entry.is_dir ? (seen.current.delete(entry.path), open(entry.path)) : fetchFile(entry))}>
                    <ItemMedia variant="icon">{!here && /^[A-Za-z]:/.test(entry.name) ? <HardDriveIcon /> : entry.is_dir ? <FolderIcon /> : <FileIcon />}</ItemMedia>
                    <ItemContent>
                      <ItemTitle className="cc-remote-name"><Marquee>{entry.name}</Marquee></ItemTitle>
                      {here && <ItemDescription>{[entry.is_dir ? "" : sizeText(entry.size), entry.modified_ms ? formatWhen(new Date(entry.modified_ms).toISOString()) : ""].filter(Boolean).join(" · ")}</ItemDescription>}
                    </ItemContent>
                </ItemButton>
                {here && (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild><Button variant="ghost" size="icon-sm" className="cc-tap" disabled={!link} aria-label={`${entry.name} ${t("more")}`}><MoreHorizontalIcon /></Button></DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="cc-remote-menu">
                      {!entry.is_dir && <DropdownMenuItem onSelect={() => fetchFile(entry)}>{rc.download}</DropdownMenuItem>}
                      <DropdownMenuItem onSelect={() => setNaming({ title: rc.rename, value: entry.name, run: (name) => named(name, entry.name, (now) => now.rename(entry.path, join(name))) })}>{rc.rename}</DropdownMenuItem>
                      <DropdownMenuItem variant="destructive" onSelect={() => erase(entry)}>{rc.del}</DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )}
              </div>
            ))}
          </ItemGroup>
        )}
      </div>
      <NamingDialog naming={naming} onClose={() => setNaming(null)} />
      {question}
      {told}
    </section>
  );
}

/** 一件在传的：多大、传到哪、停在什么原因；失败了重试从断的地方接着。 */
function TransferRow({ item, transfers }: { item: Transfer; transfers: Transfers }) {
  const over = item.state === "done" || item.state === "failed";
  const said = item.state === "failed" ? item.problem : item.state === "waiting" || item.state === "held" || item.state === "asking" ? rc.waiting : item.state === "done" ? (item.kind === "up" ? rc.uploaded : rc.downloaded) : "";
  return (
    <div className="cc-remote-transfer" data-state={item.state} data-kind={item.kind}>
      {item.state === "done" ? <CheckIcon /> : item.kind === "up" ? <ArrowUpIcon /> : <ArrowDownIcon />}
      <div className="min-w-0 flex-1">
        <Marquee>{item.name}</Marquee>
        <p className="cc-remote-transfer-note" role="status">{said || `${sizeText(item.done)} / ${sizeText(item.size)}`}</p>
        {!over && <Progress value={item.size ? Math.floor((item.done * 100) / item.size) : 0} aria-label={item.name} />}
      </div>
      {item.state === "failed" && <Button variant="outline" size="sm" onClick={() => transfers.retry(item.id)}>{t("retry")}</Button>}
      {item.state === "done" && item.kind === "down" && <Button variant="outline" size="sm" onClick={() => transfers.saveAgain(item.id)}>{rc.save}</Button>}
      <Button variant="ghost" size="icon-sm" className="cc-tap" aria-label={`${over ? t("close") : t("cancel")} ${item.name}`} onClick={() => transfers.remove(item.id)}><XIcon /></Button>
    </div>
  );
}
