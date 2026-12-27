// 远程控制 · 电脑（被控端，ADR-030）。只在 CC 桌面版里：这台电脑让不让手机控制、二维码、谁绑了这台、此刻谁在控制。
// 状态从本机桥来（remote_state），绑定从站点来；站点推事件（pearnly_remote）、桥的 changed 时重取，不定时查。
import { MonitorSmartphoneIcon, MoreHorizontalIcon, ShieldCheckIcon, SmartphoneIcon } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ConnectButton } from "@/components/connect-button";
import { QrCode } from "@/components/remote/qr-code";
import { useConfirm } from "@/components/remote/confirm";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Spinner } from "@/components/ui/spinner";
import { rc, t } from "@/i18n";
import { reportCaught } from "@/lib/caught";
import { type Desktop, desktop } from "@/lib/desktop";
import { SiteError } from "@/lib/frappe";
import { isConnected, onConnectionChange, onSiteEvent } from "@/lib/managed-agents/realtime";
import { hostCode, hostDisable, hostDisconnect, hostEnable, hostJoin, type HostSite, hostSite, type HostState, hostState, hostUnlink, REMOTE_EVENT, remoteError } from "@/lib/remote";
import { formatWhen } from "@/lib/when";

const WAIT_MS = 4000;

export function RemoteHostPage() {
  const [desk, setDesk] = useState<Desktop | null>(null);
  const [local, setLocal] = useState<HostState | null>(null);
  const [site, setSite] = useState<HostSite | null>(null);
  const [error, setError] = useState("");
  /** 本机或站点的状态取不到：说原因，给「重试」。refused = 站点拒收（这台电脑还没连上），另给「连接」。 */
  const [unread, setUnread] = useState<{ text: string; refused: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [ask, question] = useConfirm();

  const reload = useCallback(async () => {
    try {
      const found = await desktop();
      if (!found) return;
      setDesk(found);
      const now = await hostState(found);
      setLocal(now);
      if (now.status === "on") {
        let known = await hostSite().catch(async (e: unknown) => {
          // 站点不认得这台电脑：登录的人没有写账权限时就是这样，登记成只能远程控制，再取一次
          if (!(e instanceof SiteError) || !(await hostJoin(found))) throw e;
          return hostSite();
        });
        // 站点记着这台、本机的密钥却丢了：手机上会一直是离线。重新登记一次，绑过的手机不受影响
        if (known.own && !(await hostState(found)).sites?.includes(location.origin) && (await hostJoin(found))) known = await hostSite();
        setSite(known);
      }
      setUnread(null);
    } catch (e) { reportCaught(e, "remote");
      setUnread({ text: remoteError(e), refused: e instanceof SiteError });
    }
  }, []);
  useEffect(() => {
    void reload();
    const again = () => void reload();
    let off = () => {};
    let alive = true;
    void desktop().then((found) => {
      if (found && alive) off = found.onChanged(again);
    });
    const stops = [onSiteEvent(REMOTE_EVENT, again), onConnectionChange((on) => on && again())];
    return () => {
      alive = false;
      off();
      stops.forEach((stop) => stop());
    };
  }, [reload]);

  const act = async (work: () => Promise<{ ok: boolean; code?: string } | void>) => {
    setBusy(true);
    setError("");
    try {
      const done = await work();
      if (done && !done.ok) setError(rc.fail[done.code ?? "failed"] ?? rc.fail.failed);
    } catch (e) { reportCaught(e, "remote");
      setError(remoteError(e));
    } finally {
      setBusy(false);
      void reload();
    }
  };

  const on = local?.status === "on" || local?.status === "stopped";
  const active = local?.active ? { label: local.active.phone, person: site?.active?.person ?? "" } : null;
  return (
    <div data-slot="cc-scroll" className="flex min-w-0 flex-1 flex-col overflow-y-auto">
      <div className="cc-page flex flex-1 flex-col">
        <div className="cc-page-head">
          <h1 className="cc-page-title">{rc.title}</h1>
          {on && (
            <>
              {!active && !unread && (
                <span className="cc-status-line text-body" data-status={local?.status === "on" ? "online" : "attention"}>
                  <span className="cc-status-dot" />
                  {local?.status === "on" ? rc.ready : rc.stopped}
                </span>
              )}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="ghost" size="icon-sm" aria-label={t("more")} disabled={busy}><MoreHorizontalIcon /></Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem variant="destructive" onSelect={() => desk && ask({ title: rc.turnOffAsk, action: rc.turnOff, danger: true, run: () => act(() => hostDisable(desk)) })}>
                    {rc.turnOff}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </>
          )}
        </div>
        {error && <Alert variant="destructive" className="mb-(--cc-space-16)"><AlertDescription>{error}</AlertDescription></Alert>}
        {unread && (
          <Alert variant="destructive" className="mb-(--cc-space-16)">
            <AlertDescription className="flex items-center gap-(--cc-space-8)">
              <span className="min-w-0 flex-1">{unread.text}</span>
              {unread.refused && <ConnectButton />}
              <Button variant="outline" size="xs" onClick={() => void reload()}>{t("retry")}</Button>
            </AlertDescription>
          </Alert>
        )}
        {!local ? (
          !unread && <Skeleton className="h-(--cc-remote-qr-box)" />
        ) : local.status === "stopped" ? (
          <Empty className="flex-none" data-slot="cc-remote-setup" data-status="stopped">
            <EmptyHeader>
              <EmptyMedia><MonitorSmartphoneIcon /></EmptyMedia>
              <EmptyTitle>{rc.stopped}</EmptyTitle>
            </EmptyHeader>
            <EmptyContent><Button disabled={busy} onClick={() => desk && void act(() => hostEnable(desk))}>{rc.restart}</Button></EmptyContent>
          </Empty>
        ) : on ? (
          <div className="flex flex-col gap-(--cc-space-24)">
            {active && (
              <Item variant="outline" data-slot="cc-remote-active">
                <ItemMedia variant="icon"><SmartphoneIcon /></ItemMedia>
                <ItemContent>
                  <ItemTitle>{rc.controlling(active.label || rc.aPhone)}</ItemTitle>
                  {active.person && <ItemDescription>{active.person}</ItemDescription>}
                </ItemContent>
                <ItemActions>
                  <Button variant="destructive" disabled={busy} onClick={() => desk && void act(() => hostDisconnect(desk))}>{rc.disconnect}</Button>
                </ItemActions>
              </Item>
            )}
            {local.update && (
              <Item variant="outline" data-slot="cc-remote-update">
                <ItemContent><ItemTitle>{rc.newVersion}</ItemTitle></ItemContent>
                <ItemActions><Button variant="outline" size="sm" disabled={busy || !!active} onClick={() => desk && void act(() => hostEnable(desk))}>{rc.update}</Button></ItemActions>
              </Item>
            )}
            {site && <LinkCode linked={site.phones.length} onWait={reload} />}
            {(site || !unread) && <Phones site={site} busy={busy} onUnlink={(id, label) => ask({ title: rc.unlinkAsk(label), action: rc.unlink, danger: true, run: () => act(() => hostUnlink(id)) })} />}
          </div>
        ) : (
          <TurnOn state={local} busy={busy} onStart={() => desk && void act(() => hostEnable(desk))} />
        )}
      </div>
      {question}
    </div>
  );
}

/** 还没启用：一句话一个按钮；点了以后原地变成下载（真实字节）、安装（等人在 Windows 提示里选「是」）。 */
function TurnOn({ state, busy, onStart }: { state: HostState; busy: boolean; onStart: () => void }) {
  const percent = state.size ? Math.floor(((state.done ?? 0) * 100) / state.size) : 0;
  const installing = state.status === "installing";
  const downloading = state.status === "downloading" || (busy && !installing);
  return (
    <Empty className="flex-none" data-slot="cc-remote-setup" data-status={state.status}>
      <EmptyHeader>
        <EmptyMedia>{installing ? <ShieldCheckIcon /> : <MonitorSmartphoneIcon />}</EmptyMedia>
        <EmptyTitle>{installing ? rc.installing : downloading ? rc.downloading : rc.allow}</EmptyTitle>
        {installing && <EmptyDescription>{rc.approve}</EmptyDescription>}
      </EmptyHeader>
      <EmptyContent className="max-w-(--cc-remote-progress-w)">
        {installing || (downloading && !state.size) ? <Spinner /> : downloading ? (
          <Progress value={percent} aria-label={rc.downloading} />
        ) : (
          <Button onClick={onStart}>{rc.enable}</Button>
        )}
      </EmptyContent>
    </Empty>
  );
}

/** 二维码：5 分钟、只能用一次。过期就停在原处等人点「刷新」；多绑了一部手机（这张用掉了）自动换一张。 */
function LinkCode({ linked, onWait }: { linked: number; onWait: () => void }) {
  const [code, setCode] = useState<{ url: string; code: string; until: number } | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "expired" | "failed">("loading");
  const [why, setWhy] = useState("");
  const latest = useRef(0);
  const load = useCallback(async () => {
    const mine = ++latest.current;
    setState("loading");
    try {
      const made = await hostCode();
      if (mine !== latest.current) return;
      setCode(made);
      setState("ready");
    } catch (e) { reportCaught(e, "remote");
      if (mine !== latest.current) return;
      setWhy(e instanceof SiteError ? e.message : remoteError(e));
      setState("failed");
    }
  }, []);
  useEffect(() => void load(), [load, linked]);
  useEffect(() => {
    if (state !== "ready" || !code) return;
    const timer = setTimeout(() => setState("expired"), Math.max(0, code.until - Date.now()));
    // 等人扫的这几分钟里实时推送断着，就自己隔几秒看一眼绑上没有；推送通着时不多问
    const look = setInterval(() => !isConnected() && document.visibilityState === "visible" && onWait(), WAIT_MS);
    return () => {
      clearTimeout(timer);
      clearInterval(look);
    };
  }, [state, code, onWait]);
  return (
    <section className="flex flex-col items-center gap-(--cc-space-12)" data-slot="cc-remote-code" data-state={state}>
      <div className="cc-remote-qr-box">
        {code && <QrCode text={code.url} label={rc.scanWithPhone} />}
        {state !== "ready" && (
          <div className="cc-remote-qr-cover">
            {state === "loading" ? <Spinner /> : (
              <>
                <span>{state === "expired" ? rc.expired : why}</span>
                <Button variant="outline" onClick={() => void load()}>{rc.refresh}</Button>
              </>
            )}
          </div>
        )}
      </div>
      <p className="text-body">{rc.scanWithPhone}</p>
      {state === "ready" && code && <p className="text-body text-ink-3">{rc.orCode}<span className="cc-remote-code-digits">{`${code.code.slice(0, 3)} ${code.code.slice(3)}`}</span></p>}
    </section>
  );
}

function Phones({ site, busy, onUnlink }: { site: HostSite | null; busy: boolean; onUnlink: (id: string, label: string) => void }) {
  return (
    <section>
      <h2 className="cc-section-label" data-flush="">{rc.phones}</h2>
      {!site ? <Skeleton /> : !site.phones.length ? <p className="cc-empty-line">{rc.noPhones}</p> : (
        <ItemGroup>
          {site.phones.map((phone) => (
            <Item key={phone.id} role="listitem" data-slot="cc-remote-phone">
              <ItemMedia variant="icon"><SmartphoneIcon /></ItemMedia>
              <ItemContent>
                <ItemTitle>{phone.label || rc.aPhone}</ItemTitle>
                <ItemDescription>{[phone.person, rc.linkedAt(formatWhen(phone.bound_at))].filter(Boolean).join(" · ")}</ItemDescription>
              </ItemContent>
              <ItemActions>
                <Button variant="outline" size="sm" disabled={busy} onClick={() => onUnlink(phone.id, phone.label || rc.aPhone)}>{rc.unlink}</Button>
              </ItemActions>
            </Item>
          ))}
        </ItemGroup>
      )}
    </section>
  );
}
