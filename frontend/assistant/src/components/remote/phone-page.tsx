// 远程控制 · 手机（控制端，ADR-030）：我的设备（在线的在前）→ 添加设备（扫电脑上的码）→ 点一台进去操作（control.tsx）。
// 只列「本人 + 这部手机」绑过的电脑（服务端按这部手机的 Cookie 认）。
import { ChevronRightIcon, MonitorIcon, MoreHorizontalIcon, PlusIcon, ScanLineIcon } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useConfirm } from "@/components/remote/confirm";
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
import { bind, canControl, type Computer, computers, readCode, REMOTE_EVENT, removeComputer, takeTicketFromAddress } from "@/lib/remote";
import { formatWhen } from "@/lib/when";

// 画面、解码、键盘映射那一包 1 MB 以上：进了一台电脑才加载
const RemoteControl = lazy(() => import("@/components/remote/control"));

export function RemotePhonePage() {
  const [rows, setRows] = useState<Computer[] | null>(null);
  const [error, setError] = useState("");
  const [scanning, setScanning] = useState(false);
  const [using, setUsing] = useState<Computer | null>(null);
  const [fresh, setFresh] = useState("");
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
    void reload();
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
  const remove = (row: Computer) =>
    ask({ title: rc.removeAsk(row.name), action: rc.remove, danger: true, run: async () => {
      try {
        await removeComputer(row.id);
      } catch (e) { reportCaught(e, "remote");
        setError(shownError(e));
      }
      void reload();
    } });

  const groups = [[rc.online, rows?.filter((row) => row.online) ?? []], [rc.offline, rows?.filter((row) => !row.online) ?? []]] as const;
  return (
    <div data-slot="cc-scroll" className="flex min-w-0 flex-1 flex-col overflow-y-auto">
      <div className="cc-page flex flex-1 flex-col">
        <div className="cc-page-head">
          <h1 className="cc-page-title">{rc.computers}</h1>
          {!!rows?.length && <Button size="sm" onClick={() => setScanning(true)}><PlusIcon />{rc.add}</Button>}
        </div>
        {!able && <Alert className="mb-(--cc-space-16)"><AlertDescription>{rc.unsupported}</AlertDescription></Alert>}
        {error && <Alert variant="destructive" className="mb-(--cc-space-16)"><AlertDescription>{error}</AlertDescription></Alert>}
        {!rows ? (
          <div className="flex flex-col gap-(--cc-space-8)">{[0, 1].map((i) => <Skeleton key={i} className="h-(--cc-remote-row-h)" />)}</div>
        ) : !rows.length ? (
          <Empty>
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
                      <ItemButton variant="outline" disabled={!row.online || !able} data-computer={row.id} onClick={() => setUsing(row)}>
                          <ItemMedia variant="icon"><MonitorIcon /></ItemMedia>
                          <ItemContent>
                            <ItemTitle className="cc-remote-name"><Marquee>{row.name}</Marquee></ItemTitle>
                            <ItemDescription>
                              <span className="cc-status-line" data-status={row.online ? "online" : "offline"}>
                                <span className="cc-status-dot" />
                                {row.online ? rc.online : row.last_seen ? rc.lastSeen(formatWhen(row.last_seen)) : rc.offline}
                              </span>
                            </ItemDescription>
                          </ItemContent>
                          {row.online && able && <ItemActions><ChevronRightIcon /></ItemActions>}
                      </ItemButton>
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild><Button variant="ghost" size="icon-sm" className="cc-tap" aria-label={`${row.name} ${t("more")}`}><MoreHorizontalIcon /></Button></DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem variant="destructive" onSelect={() => remove(row)}>{rc.remove}</DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                  ))}
                </ItemGroup>
              </section>
            ))}
          </div>
        )}
      </div>
      <p className="sr-only" aria-live="polite">{fresh && rows?.some((row) => row.id === fresh) ? rc.added(rows.find((row) => row.id === fresh)?.name ?? "") : ""}</p>
      <Scanner open={scanning} onClose={() => setScanning(false)} onCode={scanned} />
      {question}
      {using && (
        <Suspense fallback={null}>
          <RemoteControl computer={using} onExit={() => { setUsing(null); void reload(); }} />
        </Suspense>
      )}
    </div>
  );
}
