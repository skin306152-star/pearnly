// 远程控制 · 此电脑（被控端，ADR-030）。只在 CC 桌面版里，放在「我的设备」上面：这台电脑让不让手机控制、二维码、谁绑了这台、此刻谁在控制。
// 走到哪一步都是同一张卡原地变：启用 → 下载 → 安装 → 扫码 → 可以连接；没成的原因也在这张卡里，同一时刻只有一个主按钮。
// 状态从本机桥来（remote_state），绑定从站点来；站点推事件（pearnly_remote）、桥的 changed 时重取，看得见时另外每 30 秒取一次。
import { MonitorSmartphoneIcon, MoreHorizontalIcon, QrCodeIcon, ShieldCheckIcon, SmartphoneIcon, TriangleAlertIcon, UserIcon } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { ConnectButton } from "@/components/connect-button";
import { QrCode } from "@/components/remote/qr-code";
import { useConfirm } from "@/components/remote/confirm";
import { useToast } from "@/components/toast";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Item, ItemActions, ItemContent, ItemDescription, ItemFooter, ItemGroup, ItemMedia, ItemTitle } from "@/components/ui/item";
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

export function RemoteHost() {
  const [desk, setDesk] = useState<Desktop | null>(null);
  const [local, setLocal] = useState<HostState | null>(null);
  const [site, setSite] = useState<HostSite | null>(null);
  /** 启用（重新启动）没成的原因代码：写在卡里，按钮变成「重试」。 */
  const [failed, setFailed] = useState("");
  /** 点了「启用」、本机还没说走到哪一步。停用时不算，免得卸载完那一下显示成正在下载。 */
  const [starting, setStarting] = useState(false);
  /** 本机或站点的状态取不到：说原因，给「重试」。refused = 站点拒收（这台电脑还没连上），另给「连接」。 */
  const [unread, setUnread] = useState<{ text: string; refused: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const [ask, question] = useConfirm();
  const toast = useToast();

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
      } else if (now.status === "off") setSite(null); // 停用时站点上的绑定都删了：再启用时不先显示原来那些账号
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
    // 同下面的「我的设备」（phone-page.tsx）：看得见时每 30 秒取一次，切回来也取；推送漏了，两块也一起对
    const back = () => document.visibilityState === "visible" && again();
    const look = setInterval(back, 30_000);
    document.addEventListener("visibilitychange", back);
    const stops = [onSiteEvent(REMOTE_EVENT, again), onConnectionChange((on) => on && again()), () => clearInterval(look), () => document.removeEventListener("visibilitychange", back)];
    return () => {
      alive = false;
      off();
      stops.forEach((stop) => stop());
    };
  }, [reload]);

  const act = async (work: () => Promise<{ ok: boolean; code?: string } | void>) => {
    setBusy(true);
    try {
      const done = await work();
      if (done && !done.ok) toast.show(rc.fail[done.code ?? "failed"] ?? rc.fail.failed);
    } catch (e) { reportCaught(e, "remote");
      toast.show(remoteError(e));
    } finally {
      setBusy(false);
      void reload();
    }
  };

  /** 点「启用」「重新启动」：没成的原因留在卡里。 */
  const enable = () => desk && void act(async () => {
    setFailed("");
    setStarting(true);
    try {
      const done = await hostEnable(desk);
      if (!done.ok) setFailed(done.code ?? "failed");
    } finally {
      setStarting(false);
    }
  });

  const on = local?.status === "on" || local?.status === "stopped";
  const linked = site?.accounts.length ?? 0;
  /** 已经有账号添加过以后，二维码收起来，要再给别的账号扫时点开；账号一有增减就自己收起。 */
  const [codeOpen, setCodeOpen] = useState(false);
  useEffect(() => setCodeOpen(false), [linked]);
  const showCode = !linked || codeOpen;
  const active = local?.active ? { label: local.active.phone, person: site?.active?.person ?? "" } : null;
  return (
    <div data-slot="cc-remote-here" className="mb-(--cc-space-40)">
      <div className="cc-page-head"><h1 className="cc-page-title">{rc.title}</h1></div>
      <div className="cc-remote-section-head">
        <h2>{rc.thisComputer}</h2>
        {site && !linked && local?.status === "on" && <span className="cc-status-line text-body" data-status="attention"><span className="cc-status-dot" />{rc.noPhones}</span>}
        {on && (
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
        )}
      </div>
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
        !unread && <Skeleton className="h-(--cc-remote-row-h)" />
      ) : local.status !== "on" ? (
        <Setup state={local} starting={starting} busy={busy} failed={failed} onStart={enable} />
      ) : (
        <div className="flex flex-col gap-(--cc-space-16)">
          {active ? (
            <Card slot="cc-remote-active" icon={<SmartphoneIcon />} title={rc.controlling(active.label || rc.aPhone)} fact={active.person}
              action={<Button variant="destructive" disabled={busy} onClick={() => desk && void act(() => hostDisconnect(desk))}>{rc.disconnect}</Button>} />
          ) : !site ? (
            !unread && <Skeleton className="h-(--cc-remote-row-h)" />
          ) : (
            <Card slot="cc-remote-ready" icon={linked ? <MonitorSmartphoneIcon /> : <QrCodeIcon />}
              title={linked ? <span className="cc-status-line" data-status="online"><span className="cc-status-dot" />{rc.ready}</span> : rc.scanWithPhone}
              fact={showCode && rc.scanPath}
              action={!!linked && <Button variant="outline" aria-expanded={showCode} onClick={() => setCodeOpen(!codeOpen)}>{showCode ? rc.hideCode : rc.showCode}</Button>}>
              {showCode && <LinkCode linked={linked} onWait={reload} />}
            </Card>
          )}
          {local.update && (
            <Card slot="cc-remote-update" title={rc.newVersion}
              action={<Button variant="outline" disabled={busy || !!active} onClick={() => desk && void act(() => hostEnable(desk))}>{rc.update}</Button>} />
          )}
          {!!linked && site && <Accounts site={site} busy={busy} onUnlink={(id, person) => ask({ title: rc.unlinkAsk(person), action: rc.unlink, danger: true, run: () => act(() => hostUnlink(id)) })} />}
        </div>
      )}
      {question}
      {toast.node}
    </div>
  );
}

/** 「此电脑」的那张卡：图标、一句状态、一个按钮；进度条、二维码放在下面。 */
function Card({ slot, status, icon, title, fact, action, children }: {
  slot: string; status?: string; icon?: ReactNode; title: ReactNode; fact?: ReactNode; action?: ReactNode; children?: ReactNode;
}) {
  return (
    <Item variant="outline" className="cc-remote-card" data-slot={slot} data-status={status}>
      {icon && <ItemMedia variant="icon">{icon}</ItemMedia>}
      <ItemContent aria-live="polite">
        <ItemTitle>{title}</ItemTitle>
        {fact && <ItemDescription>{fact}</ItemDescription>}
      </ItemContent>
      {action && <ItemActions>{action}</ItemActions>}
      {children && <ItemFooter className="justify-center">{children}</ItemFooter>}
    </Item>
  );
}

/** 还不能连：没启用、下载（真实字节）、安装（等人在 Windows 提示里选「是」）、没成（说原因，重试）、装着没运行。 */
function Setup({ state, starting, busy, failed, onStart }: { state: HostState; starting: boolean; busy: boolean; failed: string; onStart: () => void }) {
  const card = { slot: "cc-remote-setup", status: state.status };
  if (state.status === "installing") return <Card {...card} icon={<ShieldCheckIcon />} title={rc.installing} fact={rc.approve} action={<Spinner />} />;
  if (state.status === "downloading" || starting) {
    const percent = state.size ? Math.floor(((state.done ?? 0) * 100) / state.size) : 0;
    return (
      <Card {...card} icon={<MonitorSmartphoneIcon />} title={rc.downloading} action={state.size ? <span className="text-ink-3 text-body tabular-nums">{percent}%</span> : <Spinner />}>
        {!!state.size && <Progress value={percent} aria-label={rc.downloading} />}
      </Card>
    );
  }
  if (failed) {
    return <Card {...card} icon={<TriangleAlertIcon />} title={rc.fail[failed] ?? rc.fail.failed} fact={failed === "declined" && rc.approve} action={<Button disabled={busy} onClick={onStart}>{t("retry")}</Button>} />;
  }
  const stopped = state.status === "stopped";
  return <Card {...card} icon={<MonitorSmartphoneIcon />} title={stopped ? rc.stopped : rc.allow} action={<Button disabled={busy} onClick={onStart}>{stopped ? rc.restart : rc.enable}</Button>} />;
}

/** 二维码：5 分钟、只能用一次。过期就停在原处等人点「刷新」；又有账号添加了（这张用掉了）自动换一张。 */
function LinkCode({ linked, onWait }: { linked: number; onWait: () => void }) {
  const [code, setCode] = useState<{ url: string; until: number } | null>(null);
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
    <section className="py-(--cc-space-8)" data-slot="cc-remote-code" data-state={state}>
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
    </section>
  );
}

function Accounts({ site, busy, onUnlink }: { site: HostSite; busy: boolean; onUnlink: (id: string, person: string) => void }) {
  return (
    <section>
      <h3 className="cc-section-label" data-flush="">{rc.phones}</h3>
        <ItemGroup>
          {site.accounts.map((account) => (
            <Item key={account.id} role="listitem" data-slot="cc-remote-account">
              <ItemMedia variant="icon"><UserIcon /></ItemMedia>
              <ItemContent>
                <ItemTitle>{account.person}</ItemTitle>
                <ItemDescription>{[account.added_by, rc.linkedAt(formatWhen(account.bound_at))].filter(Boolean).join(" · ")}</ItemDescription>
              </ItemContent>
              <ItemActions>
                <Button variant="outline" size="sm" disabled={busy} onClick={() => onUnlink(account.id, account.person)}>{rc.unlink}</Button>
              </ItemActions>
            </Item>
          ))}
        </ItemGroup>
    </section>
  );
}
