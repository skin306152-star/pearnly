// 远程控制 · 电脑里的文件（控制端，ADR-030）：一层一层进文件夹，上传、下载、新建文件夹、重命名、删除。
// 删除、同名替换先问一次（永久删除，不进回收站），做成了记进这次连接的记录。
import { ArrowUpIcon, FileIcon, FolderIcon, FolderPlusIcon, HardDriveIcon, MoreHorizontalIcon, UploadIcon, XIcon } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useConfirm } from "@/components/remote/confirm";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { ItemButton, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { Marquee } from "@/components/ui/marquee";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { rc, t } from "@/i18n";
import { type Entry, type Folder, RemoteFailure, type RemoteLink } from "@/lib/remote-link";
import { reportCaught } from "@/lib/caught";
import { formatWhen } from "@/lib/when";

const UNITS = ["B", "KB", "MB", "GB", "TB"];
function sizeText(bytes: number): string {
  let value = bytes, unit = 0;
  for (; value >= 1024 && unit < UNITS.length - 1; unit++) value /= 1024;
  return `${unit && value < 10 ? value.toFixed(1) : Math.round(value)} ${UNITS[unit]}`;
}

export function RemoteFiles({ link, onClose, onChange }: { link: RemoteLink; onClose: () => void; onChange: (action: "delete" | "overwrite", path: string) => void }) {
  const [folder, setFolder] = useState<Folder | null>(null);
  const [loading, setLoading] = useState(true);
  const [problem, setProblem] = useState("");
  const [moving, setMoving] = useState<{ name: string; fraction: number } | null>(null);
  const [naming, setNaming] = useState<{ title: string; value: string; run: (name: string) => Promise<unknown> } | null>(null);
  const [ask, question] = useConfirm();
  const picker = useRef<HTMLInputElement>(null);

  const attempt = useCallback(async (work: () => Promise<unknown>) => {
    setProblem("");
    try {
      await work();
    } catch (e) {
      // 电脑给的原因（没有权限、文件被占用）照原文说；别的只说通用一句
      if (!(e instanceof RemoteFailure)) reportCaught(e, "remote");
      setProblem((e instanceof RemoteFailure && e.message) || t("somethingWrong"));
    }
  }, []);
  const open = useCallback((path: string) => attempt(async () => {
    setLoading(true);
    try {
      setFolder(path ? await link.list(path) : await link.roots());
    } finally {
      setLoading(false);
    }
  }), [attempt, link]);
  useEffect(() => void open(""), [open]);

  const here = folder?.path ?? "";
  const join = (name: string) => (here.endsWith(folder?.separator ?? "\\") ? here + name : here + (folder?.separator ?? "\\") + name);
  const reload = () => open(here);
  const send = async (file: File, replace: boolean) => {
    await attempt(async () => {
      setMoving({ name: file.name, fraction: 0 });
      await link.upload(join(file.name), file, (fraction) => setMoving({ name: file.name, fraction }));
      if (replace) onChange("overwrite", join(file.name));
    });
    setMoving(null);
    await reload();
  };
  const picked = async (files: File[]) => {
    for (const file of files) {
      const same = folder?.entries.find((entry) => entry.name.toLowerCase() === file.name.toLowerCase());
      if (!same) await send(file, false);
      else await new Promise<void>((next) => ask({ title: rc.overwriteAsk(file.name), action: rc.replace, danger: true, run: () => send(file, true).then(next), skip: next }));
    }
  };
  const fetchFile = (entry: Entry) => attempt(async () => {
    setMoving({ name: entry.name, fraction: 0 });
    try {
      const url = URL.createObjectURL(await link.download(entry.path, (fraction) => setMoving({ name: entry.name, fraction })));
      const anchor = Object.assign(document.createElement("a"), { href: url, download: entry.name });
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } finally {
      setMoving(null);
    }
  });
  const erase = (entry: Entry) =>
    ask({ title: rc.delAsk(entry.name), fact: rc.delForever, action: rc.del, danger: true, run: async () => {
      await attempt(async () => {
        await link.remove(entry.path, entry.is_dir);
        onChange("delete", entry.path);
      });
      await reload();
    } });

  return (
    <section className="cc-remote-panel" aria-label={rc.files} data-slot="cc-remote-files">
      <header className="cc-remote-panel-head">
        <Button variant="ghost" size="icon" disabled={!here} aria-label={rc.up} title={rc.up} onClick={() => void open(folder?.parent ?? "")}><ArrowUpIcon /></Button>
        <h2 className="min-w-0 flex-1"><Marquee className="block">{here || rc.thisPc}</Marquee></h2>
        <Button variant="ghost" size="icon" disabled={!here} aria-label={rc.newFolder} title={rc.newFolder} onClick={() => setNaming({ title: rc.newFolder, value: "", run: (name) => link.makeFolder(join(name)) })}><FolderPlusIcon /></Button>
        <Button variant="ghost" size="icon" disabled={!here || !!moving} aria-label={rc.upload} title={rc.upload} onClick={() => picker.current?.click()}><UploadIcon /></Button>
        <Button variant="ghost" size="icon" aria-label={t("close")} onClick={onClose}><XIcon /></Button>
        <input ref={picker} type="file" multiple hidden onChange={(e) => { const files = [...(e.target.files ?? [])]; e.target.value = ""; void picked(files); }} />
      </header>
      {moving && <div className="cc-remote-moving"><Marquee>{moving.name}</Marquee><Progress value={Math.floor(moving.fraction * 100)} aria-label={moving.name} /></div>}
      {problem && <Alert variant="destructive" className="m-(--cc-space-12)"><AlertDescription>{problem}</AlertDescription></Alert>}
      <div className="cc-remote-panel-body">
        {loading && !folder ? [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-(--cc-remote-row-h)" />) : folder && !folder.entries.length ? <p className="cc-empty-line">{rc.folderEmpty}</p> : (
          <ItemGroup aria-busy={loading}>
            {folder?.entries.map((entry) => (
              <div key={entry.path} role="listitem" className="cc-remote-row">
                <ItemButton size="sm" onClick={() => void (entry.is_dir ? open(entry.path) : fetchFile(entry))}>
                    <ItemMedia variant="icon">{!here ? <HardDriveIcon /> : entry.is_dir ? <FolderIcon /> : <FileIcon />}</ItemMedia>
                    <ItemContent>
                      <ItemTitle className="cc-remote-name"><Marquee>{entry.name}</Marquee></ItemTitle>
                      {here && <ItemDescription>{[entry.is_dir ? "" : sizeText(entry.size), entry.modified_ms ? formatWhen(new Date(entry.modified_ms).toISOString()) : ""].filter(Boolean).join(" · ")}</ItemDescription>}
                    </ItemContent>
                </ItemButton>
                {here && (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild><Button variant="ghost" size="icon-sm" className="cc-tap" aria-label={`${entry.name} ${t("more")}`}><MoreHorizontalIcon /></Button></DropdownMenuTrigger>
                    <DropdownMenuContent align="end" className="cc-remote-menu">
                      {!entry.is_dir && <DropdownMenuItem onSelect={() => void fetchFile(entry)}>{rc.download}</DropdownMenuItem>}
                      <DropdownMenuItem onSelect={() => setNaming({ title: rc.rename, value: entry.name, run: (name) => link.rename(entry.path, join(name)) })}>{rc.rename}</DropdownMenuItem>
                      <DropdownMenuItem variant="destructive" onSelect={() => erase(entry)}>{rc.del}</DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                )}
              </div>
            ))}
          </ItemGroup>
        )}
      </div>
      <Dialog open={!!naming} onOpenChange={(next) => !next && setNaming(null)}>
        <DialogContent aria-describedby={undefined} className="cc-remote-naming">
          <DialogTitle>{naming?.title}</DialogTitle>
          <form className="contents" onSubmit={(e) => {
            e.preventDefault();
            const name = naming?.value.trim();
            const run = naming?.run;
            if (!name || !run) return;
            setNaming(null);
            void attempt(() => run(name)).then(reload);
          }}>
            <Input autoFocus aria-label={rc.copyName} value={naming?.value ?? ""} onChange={(e) => setNaming((now) => now && { ...now, value: e.target.value })} />
            <DialogFooter><Button type="submit" disabled={!naming?.value.trim()}>{rc.save}</Button></DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
      {question}
    </section>
  );
}
