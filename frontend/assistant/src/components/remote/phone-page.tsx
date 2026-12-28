// 远程控制 · 控制端（手机与电脑的浏览器，ADR-030）：我的设备→ 添加设备（手机扫电脑上的码）→ 这台电脑的页：
// 进入桌面、文件、终端（control.tsx），重命名、移除。
// 「添加设备」只在扫得了码的手机、平板上出；电脑上没有这个按钮，说清去哪台电脑上做，扫好了自己出现在列表里。
// 列的是这个账号添加过的电脑：哪台设备扫的都算，登录同一账号的各处看到的一样。
import { ArrowLeftIcon, ChevronRightIcon, FolderIcon, MonitorIcon, MoreHorizontalIcon, PlusIcon, ScanLineIcon, SquareTerminalIcon } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { useConfirm } from "@/components/remote/confirm";
import { useControlling } from "@/components/remote/control-host";
import { type Naming, NamingDialog } from "@/components/remote/naming";
import { Scanner } from "@/components/remote/scanner";
import { useToast } from "@/components/toast";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Item, ItemActions, ItemButton, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { Marquee } from "@/components/ui/marquee";
import { Skeleton } from "@/components/ui/skeleton";
import { rc, t } from "@/i18n";
import { reportCaught, withReport } from "@/lib/caught";
import { transientError } from "@/lib/frappe";
import { onConnectionChange, onSiteEvent } from "@/lib/managed-agents/realtime";
import { useBackLayer } from "@/lib/back-stack";
import { isDesktopApp } from "@/lib/desktop";
import { touchOnly } from "@/lib/touch";
import { bind, canShow, type Computer, devices, readCode, REMOTE_EVENT, remoteError, removeComputer, renameComputer, takeTicketFromAddress } from "@/lib/remote";
import { formatWhen } from "@/lib/when";

/** `top`：CC 桌面版里，「我的设备」上面还有「此电脑」那一块（host-page.tsx）；点进一台电脑时先收起。 */
export function RemotePhonePage({ top }: { top?: ReactNode }) {
  const [rows, setRows] = useState<Computer[] | null>(null);
  const [error, setError] = useState("");
  const [scanning, setScanning] = useState(false);
  const using = useControlling((s) => s.computer);
  const [fresh, setFresh] = useState("");
  const [picked, setPicked] = useState("");
  const [naming, setNaming] = useState<Naming | null>(null);
  const [ask, question] = useConfirm();
  const toast = useToast();
  const [able, setAble] = useState(true); // 问出来之前当看得了，免得一进来先闪一下「不支持」
  useEffect(() => void canShow().then(setAble), []);

  const reload = useCallback(async () => {
    try {
      setRows(await devices());
      setError("");
    } catch (e) { reportCaught(e, "remote");
      setError(remoteError(e));
    }
  }, []);
  useEffect(() => {
    const again = () => document.visibilityState === "visible" && void reload();
    document.addEventListener("visibilitychange", again);
    const stops = [onSiteEvent(REMOTE_EVENT, again), onConnectionChange((on) => on && again())];
    // 在线状态：页面开着、看得见时每 30 秒取一次
    const timer = setInterval(again, 30_000);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", again);
      stops.forEach((stop) => stop());
    };
  }, [reload]);

  // 退出控制回来：重取一次在线状态
  useEffect(() => void (!using && reload()), [using, reload]);

  /** 送这张票之前绑着哪几台：票只能用一次，绑成了而回音丢在路上时，再送会说过期——看列表里多没多出一台来认。 */
  const before = useRef<{ ticket: string; ids: Set<string> } | null>(null);
  const link = useCallback(async (ticket: string): Promise<{ problem: string; again?: boolean }> => {
    try {
      if (before.current?.ticket !== ticket) before.current = { ticket, ids: new Set((await devices()).map((row) => row.id)) };
      const made = await bind(ticket);
      setFresh(made.computer);
      await reload();
      setPicked(made.computer); // 直接到这台电脑的页，下一步就是「进入桌面」
      return { problem: "" };
    } catch (e) { reportCaught(e, "remote");
      const known = before.current?.ticket === ticket ? before.current.ids : null;
      const now = known && await devices().catch(withReport(() => null, "remote"));
      const added = now && now.find((row) => !known.has(row.id));
      if (added) {
        setRows(now);
        setFresh(added.id);
        setPicked(added.id);
        return { problem: "" };
      }
      return { problem: remoteError(e), again: transientError(e) };
    }
  }, [reload]);
  // 用手机自带相机扫的：地址里带着票，打开就绑（只取一次）；没送到的留着，点重试再送
  const [linking, setLinking] = useState(false);
  const [unlinked, setUnlinked] = useState<{ problem: string; ticket: string } | null>(null);
  const linkNow = useCallback(async (ticket: string) => {
    setUnlinked(null);
    setLinking(true);
    const said = await link(ticket);
    setLinking(false);
    if (said.problem) setUnlinked({ problem: said.problem, ticket: said.again ? ticket : "" });
  }, [link]);
  const taken = useRef(false);
  useEffect(() => {
    if (taken.current) return;
    taken.current = true;
    const ticket = takeTicketFromAddress();
    if (ticket) void linkNow(ticket);
  }, [linkNow]);

  const scanned = async (text: string) => {
    const found = readCode(text);
    if ("problem" in found) return { problem: rc[found.problem] };
    const said = await link(found.ticket);
    if (!said.problem) {
      setUnlinked(null);
      setScanning(false);
    }
    return said;
  };
  /** 回没做成的原因；做成了是空串。 */
  const change = async (work: () => Promise<unknown>): Promise<string> => {
    try {
      await work();
    } catch (e) { reportCaught(e, "remote");
      return remoteError(e);
    }
    await reload();
    return "";
  };
  const remove = (row: Computer) =>
    ask({ title: rc.removeAsk(row.name), action: rc.remove, danger: true, run: async () => {
      const said = await change(() => removeComputer(row.id));
      if (said) toast.show(said);
      else setPicked("");
    } });
  // 新添加的那台：说一句，一台只说一次（随后改名不再说）
  const saidFor = useRef("");
  const freshName = rows?.find((row) => row.id === fresh)?.name ?? "";
  const { show: tell } = toast;
  useEffect(() => {
    if (!freshName || saidFor.current === fresh) return;
    saidFor.current = fresh;
    tell(rc.added(freshName));
  }, [fresh, freshName, tell]);
  const canScan = touchOnly();
  const add = () => setScanning(true);
  // 开着这一页时多出来的一台（手机刚扫好的）：标出来
  const known = useRef<Set<string> | null>(null);
  useEffect(() => {
    if (!rows) return;
    const added = known.current && rows.find((row) => !known.current?.has(row.id));
    known.current = new Set(rows.map((row) => row.id));
    if (added) setFresh(added.id);
  }, [rows]);
  const chosen = rows?.find((row) => row.id === picked);
  // 手机返回键：设备页先回列表
  useBackLayer(!!chosen, () => setPicked(""));

  return (
    <div data-slot="cc-scroll" className="flex min-w-0 flex-1 flex-col overflow-y-auto">
      <div className="cc-page flex flex-1 flex-col">
        {top && <div hidden={!!chosen}>{top}</div>}
        {chosen ? (
          <ComputerPage
            row={chosen}
            able={able}
            error={error}
            onReload={() => void reload()}
            onBack={() => setPicked("")}
            onOpen={(start) => useControlling.setState({ computer: chosen, start })}
            onRename={() => setNaming({ title: rc.rename, value: chosen.name, max: 60, run: (name) => change(() => renameComputer(chosen.id, name)) })}
            onRemove={() => remove(chosen)}
          />
        ) : (<>
        <div className={top ? "cc-remote-section-head" : "cc-page-head"}>
          {top ? <h2>{rc.computers}</h2> : <h1 className="cc-page-title">{rc.computers}</h1>}
          {canScan && !!rows?.length && <Button size="sm" onClick={add}><PlusIcon />{rc.add}</Button>}
        </div>
        {!able && <Alert className="mb-(--cc-space-16)"><AlertDescription>{unsupportedText()}</AlertDescription></Alert>}
        {unlinked && <Problem text={unlinked.problem} onRetry={unlinked.ticket ? () => void linkNow(unlinked.ticket) : undefined} />}
        <Problem text={error} onRetry={() => void reload()} />
        {!rows && error ? null : !rows || linking ? (
          <div className="flex flex-col gap-(--cc-space-8)">{[0, 1].map((i) => <Skeleton key={i} className="h-(--cc-remote-row-h)" />)}</div>
        ) : !rows.length && canScan ? (
          <Empty className="flex-none">
            <EmptyHeader>
              <EmptyMedia><MonitorIcon /></EmptyMedia>
              <EmptyTitle>{rc.none}</EmptyTitle>
              <EmptyDescription>{rc.scanFirst}</EmptyDescription>
            </EmptyHeader>
            <EmptyContent><Button onClick={add}><ScanLineIcon />{rc.add}</Button></EmptyContent>
          </Empty>
        ) : !rows.length ? (
          <Item variant="outline" className="cc-remote-card" data-slot="cc-remote-none">
            <ItemMedia variant="icon"><MonitorIcon /></ItemMedia>
            <ItemContent><ItemTitle>{rc.none}</ItemTitle><ItemDescription>{rc.addFrom}</ItemDescription></ItemContent>
          </Item>
        ) : (
          <div className="flex flex-col gap-(--cc-space-24)">
            <section>
              <h2 className="cc-section-label" data-flush="">{rc.pcs} {rows.length}</h2>
              <ItemGroup className="cc-remote-list">
                {rows.map((row) => (
                  <div key={row.id} role="listitem" className="cc-remote-row" data-fresh={row.id === fresh || undefined}>
                    <ItemButton variant="outline" data-computer={row.id} disabled={row.here} onClick={() => setPicked(row.id)}>
                      <ItemMedia variant="icon"><MonitorIcon /></ItemMedia>
                      <ItemContent>
                        <ItemTitle className="cc-remote-name"><Marquee>{row.name}</Marquee>{row.here && <Badge variant="secondary">{rc.here}</Badge>}</ItemTitle>
                        <ItemDescription><ComputerStatus row={row} /></ItemDescription>
                      </ItemContent>
                      {!row.here && <ItemActions><ChevronRightIcon /></ItemActions>}
                    </ItemButton>
                  </div>
                ))}
              </ItemGroup>
              {!canScan && rows.every((row) => row.here) && <p className="cc-empty-line">{rc.addFrom}</p>}
            </section>
          </div>
        )}
        </>)}
      </div>
      <NamingDialog naming={naming} onClose={() => setNaming(null)} />
      <Scanner open={scanning} onClose={() => setScanning(false)} onCode={scanned} />
      {question}
      {toast.node}
    </div>
  );
}

/** 出错说一句，能重来的给「重试」。 */
function Problem({ text, onRetry }: { text: string; onRetry?: () => void }) {
  if (!text) return null;
  return (
    <Alert variant="destructive" className="mb-(--cc-space-16)">
      <AlertDescription className="flex items-center gap-(--cc-space-8)">
        <span className="min-w-0 flex-1">{text}</span>
        {onRetry && <Button variant="outline" size="sm" onClick={onRetry}>{t("retry")}</Button>}
      </AlertDescription>
    </Alert>
  );
}

const unsupportedText = () => isDesktopApp() ? rc.needCc : (/iPhone|iPad|Macintosh/.test(navigator.userAgent) ? rc.needIos : rc.needBrowser);

function ComputerStatus({ row }: { row: Computer }) {
  return (
    <span className={row.online ? "cc-status-line" : "cc-status-line text-ink-3"} data-status={row.online ? "online" : undefined}>
      <span className="cc-status-dot" />
      {row.online ? rc.online : row.last_seen ? rc.lastSeen(formatWhen(row.last_seen)) : rc.offline}
    </span>
  );
}

/** 一台电脑的页：主按钮进桌面，旁边直接进文件、终端；下面几项信息。 */
function ComputerPage({ row, able, error, onReload, onBack, onOpen, onRename, onRemove }: {
  row: Computer; able: boolean; error: string; onReload: () => void; onBack: () => void; onOpen: (start: "" | "files" | "terminal") => void; onRename: () => void; onRemove: () => void;
}) {
  const facts = [[rc.info.name, row.computer], [rc.info.version, row.version], [rc.info.linked, formatWhen(row.bound_at)], [rc.info.seen, formatWhen(row.last_seen)]];
  const ready = row.online && able;
  return (
    <div data-slot="cc-remote-computer">
      <div className="cc-page-head">
        <Button variant="ghost" size="icon" className="cc-tap" aria-label={t("back")} onClick={onBack}><ArrowLeftIcon /></Button>
        <h1 className="cc-page-title"><Marquee className="cc-page-title-text">{row.name}</Marquee></h1>
        <DropdownMenu>
          <DropdownMenuTrigger asChild><Button variant="ghost" size="icon" className="cc-tap" aria-label={t("more")}><MoreHorizontalIcon /></Button></DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={onRename}>{rc.rename}</DropdownMenuItem>
            <DropdownMenuItem variant="destructive" onSelect={onRemove}>{rc.remove}</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <Problem text={error} onRetry={onReload} />
      {!able && <Alert className="mb-(--cc-space-16)"><AlertDescription>{unsupportedText()}</AlertDescription></Alert>}
      <Empty className="flex-none">
        <EmptyHeader>
          <EmptyMedia><MonitorIcon /></EmptyMedia>
          <ComputerStatus row={row} />
          {!row.online && <EmptyDescription>{rc.offlineNext}</EmptyDescription>}
        </EmptyHeader>
        <EmptyContent>
          <Button disabled={!ready} onClick={() => onOpen("")}>{rc.openDesktop}</Button>
          <div className="flex gap-(--cc-space-8)">
            <Button variant="outline" disabled={!ready} onClick={() => onOpen("files")}><FolderIcon />{rc.files}</Button>
            <Button variant="outline" disabled={!ready} onClick={() => onOpen("terminal")}><SquareTerminalIcon />{rc.terminal}</Button>
          </div>
        </EmptyContent>
      </Empty>
      <dl className="cc-remote-facts">
        {facts.map(([label, value]) => value && (
          <div key={label} className="cc-settings-row" data-field="">
            <dt className="text-body">{label}</dt>
            <dd className="text-ink-3 text-body">{value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
