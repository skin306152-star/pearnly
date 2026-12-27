// 远程控制 · 手机（控制端，ADR-030）：我的设备（在线的在前）→ 添加设备（扫电脑上的码）→ 点一台到它的页：
// 进入桌面、文件、终端（control.tsx），重命名、移除。
// 只列「本人 + 这部手机」绑过的电脑（服务端按这部手机的 Cookie 认）。
import { ArrowLeftIcon, ChevronRightIcon, FolderIcon, MonitorIcon, MoreHorizontalIcon, PlusIcon, ScanLineIcon, SquareTerminalIcon } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useConfirm } from "@/components/remote/confirm";
import { useControlling } from "@/components/remote/control-host";
import { type Naming, NamingDialog } from "@/components/remote/naming";
import { Scanner } from "@/components/remote/scanner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Empty, EmptyContent, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { ItemActions, ItemButton, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { Marquee } from "@/components/ui/marquee";
import { Skeleton } from "@/components/ui/skeleton";
import { rc, t } from "@/i18n";
import { reportCaught } from "@/lib/caught";
import { shownError } from "@/lib/frappe";
import { onConnectionChange, onSiteEvent } from "@/lib/managed-agents/realtime";
import { useBackLayer } from "@/lib/back-stack";
import { bind, canControl, type Computer, computers, readCode, REMOTE_EVENT, removeComputer, renameComputer, takeTicketFromAddress } from "@/lib/remote";
import { formatWhen } from "@/lib/when";

export function RemotePhonePage() {
  const [rows, setRows] = useState<Computer[] | null>(null);
  const [error, setError] = useState("");
  const [scanning, setScanning] = useState(false);
  const using = useControlling((s) => s.computer);
  const [fresh, setFresh] = useState("");
  const [picked, setPicked] = useState("");
  const [naming, setNaming] = useState<Naming | null>(null);
  const [ask, question] = useConfirm();
  const able = canControl();

  const reload = useCallback(async () => {
    try {
      setRows(await computers());
      setError("");
    } catch (e) { reportCaught(e, "remote");
      setError(shownError(e));
      setRows((before) => before ?? []);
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

  const link = useCallback(async (ticket: string): Promise<string> => {
    try {
      const made = await bind(ticket);
      setFresh(made.computer);
      await reload();
      return "";
    } catch (e) { reportCaught(e, "remote");
      return shownError(e);
    }
  }, [reload]);
  // 用手机自带相机扫的：地址里带着票，打开就绑（只取一次）
  const taken = useRef(false);
  useEffect(() => {
    if (taken.current) return;
    taken.current = true;
    const ticket = takeTicketFromAddress();
    if (ticket) void link(ticket).then(setError);
  }, [link]);

  const scanned = async (text: string) => {
    const found = readCode(text);
    if ("problem" in found) return rc[found.problem];
    const said = await link(found.ticket);
    if (!said) setScanning(false);
    return said;
  };
  const change = async (work: () => Promise<unknown>) => {
    try {
      await work();
      await reload();
    } catch (e) { reportCaught(e, "remote");
      setError(shownError(e));
    }
  };
  const remove = (row: Computer) =>
    ask({ title: rc.removeAsk(row.name), action: rc.remove, danger: true, run: () => change(() => removeComputer(row.id)).then(() => setPicked("")) });
  const chosen = rows?.find((row) => row.id === picked);
  // 手机返回键：设备页先回列表
  useBackLayer(!!chosen, () => setPicked(""));

  const groups = [[rc.online, rows?.filter((row) => row.online) ?? []], [rc.offline, rows?.filter((row) => !row.online) ?? []]] as const;
  return (
    <div data-slot="cc-scroll" className="flex min-w-0 flex-1 flex-col overflow-y-auto">
      <div className="cc-page flex flex-1 flex-col">
        {chosen ? (
          <ComputerPage
            row={chosen}
            able={able}
            error={error}
            onBack={() => setPicked("")}
            onOpen={(start) => useControlling.setState({ computer: chosen, start })}
            onRename={() => setNaming({ title: rc.rename, value: chosen.name, run: (name) => change(() => renameComputer(chosen.id, name)) })}
            onRemove={() => remove(chosen)}
          />
        ) : (<>
        <div className="cc-page-head">
          <h1 className="cc-page-title">{rc.computers}</h1>
          {!!rows?.length && <Button size="sm" onClick={() => setScanning(true)}><PlusIcon />{rc.add}</Button>}
        </div>
        {!able && <Alert className="mb-(--cc-space-16)"><AlertDescription>{rc.unsupported}</AlertDescription></Alert>}
        {error && <Alert variant="destructive" className="mb-(--cc-space-16)"><AlertDescription>{error}</AlertDescription></Alert>}
        {!rows ? (
          <div className="flex flex-col gap-(--cc-space-8)">{[0, 1].map((i) => <Skeleton key={i} className="h-(--cc-remote-row-h)" />)}</div>
        ) : !rows.length ? (
          <Empty className="flex-none">
            <EmptyHeader>
              <EmptyMedia><MonitorIcon /></EmptyMedia>
              <EmptyTitle>{rc.none}</EmptyTitle>
            </EmptyHeader>
            <EmptyContent><Button onClick={() => setScanning(true)}><ScanLineIcon />{rc.add}</Button></EmptyContent>
          </Empty>
        ) : (
          <div className="flex flex-col gap-(--cc-space-24)">
            {groups.map(([label, list]) => !!list.length && (
              <section key={label}>
                <h2 className="cc-section-label" data-flush="">{label} {list.length}</h2>
                <ItemGroup className="cc-remote-list">
                  {list.map((row) => (
                    <div key={row.id} role="listitem" className="cc-remote-row" data-fresh={row.id === fresh || undefined}>
                      <ItemButton variant="outline" data-computer={row.id} onClick={() => setPicked(row.id)}>
                        <ItemMedia variant="icon"><MonitorIcon /></ItemMedia>
                        <ItemContent>
                          <ItemTitle className="cc-remote-name"><Marquee>{row.name}</Marquee></ItemTitle>
                          <ItemDescription><ComputerStatus row={row} /></ItemDescription>
                        </ItemContent>
                        <ItemActions><ChevronRightIcon /></ItemActions>
                      </ItemButton>
                    </div>
                  ))}
                </ItemGroup>
              </section>
            ))}
          </div>
        )}
        </>)}
      </div>
      <NamingDialog naming={naming} onClose={() => setNaming(null)} />
      <p className="sr-only" aria-live="polite">{fresh && rows?.some((row) => row.id === fresh) ? rc.added(rows.find((row) => row.id === fresh)?.name ?? "") : ""}</p>
      <Scanner open={scanning} onClose={() => setScanning(false)} onCode={scanned} />
      {question}
    </div>
  );
}

function ComputerStatus({ row }: { row: Computer }) {
  return (
    <span className="cc-status-line" data-status={row.online ? "online" : "offline"}>
      <span className="cc-status-dot" />
      {row.online ? rc.online : row.last_seen ? rc.lastSeen(formatWhen(row.last_seen)) : rc.offline}
    </span>
  );
}

/** 一台电脑的页：主按钮进桌面，旁边直接进文件、终端；下面几项信息。 */
function ComputerPage({ row, able, error, onBack, onOpen, onRename, onRemove }: {
  row: Computer; able: boolean; error: string; onBack: () => void; onOpen: (start: "" | "files" | "terminal") => void; onRename: () => void; onRemove: () => void;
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
      {error && <Alert variant="destructive" className="mb-(--cc-space-16)"><AlertDescription>{error}</AlertDescription></Alert>}
      {!able && <Alert className="mb-(--cc-space-16)"><AlertDescription>{rc.unsupported}</AlertDescription></Alert>}
      <Empty className="flex-none">
        <EmptyHeader>
          <EmptyMedia><MonitorIcon /></EmptyMedia>
          <ComputerStatus row={row} />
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
