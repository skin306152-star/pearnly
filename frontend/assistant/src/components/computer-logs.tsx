// 「设置 → 连接」电脑那一行「···」→「取日志 ›」最近 6 / 24 / 72 小时（NLT #9，12-03）：请那台电脑把日志打包交回，
// 交回后行内出「下载日志」。只有产品声明了 connect.logs（服务端只对管理员声明，接口也只给管理员）才出；ERP 与 Cowork
// 同一个组件，接口前缀按声明（ERP：pearnly_core.cc_desktop.logs_api.，Cowork：pearnly_cowork.folder_intake.logs_api.）。
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, SubMenu } from "@/components/ui/menu";
import { postMethod, shownError, siteFetch } from "@/lib/frappe";
import { useProjects } from "@/lib/managed-agents/projects";
import { st } from "../i18n";
import { reportCaught } from "../lib/caught";

export const LOG_HOURS = [6, 24, 72] as const;
const POLL_MS = 3000;

type Reply = { request?: string; status?: string; code?: string; reason?: string };
/** 一台电脑这一次取日志走到哪：取中 / 可下载 / 没取到（带一句给人看的话）。 */
export type LogState = { phase: "waiting" | "done" | "failed"; request?: string; note?: string };
type Target = { id?: string; connection?: string };

/** 一行的状态键：Cowork 同一台电脑在两条连接上各一行，按连接分开。 */
export const logsKey = (row: Target) => `${row.connection ?? ""}:${row.id ?? ""}`;

function noteOf(reply: Reply): string {
  if (reply.reason === "offline") return st.status.offline;
  if (reply.reason === "update_needed") return st.needsUpdate;
  return st.logsFailed;
}

// map: computer-logs
export function useComputerLogs() {
  const api = useProjects((s) => s.connect.logs ?? "");
  const [states, setStates] = useState<Record<string, LogState>>({});
  const timers = useRef<Record<string, number>>({});
  useEffect(() => () => Object.values(timers.current).forEach((timer) => window.clearTimeout(timer)), []);
  const set = (key: string, value: LogState) => setStates((before) => ({ ...before, [key]: value }));
  const poll = useCallback(
    (key: string, request: string) => {
      timers.current[key] = window.setTimeout(async () => {
        try {
          const res = await siteFetch(`/api/method/${api}status?${new URLSearchParams({ request })}`, { cache: "no-store" });
          const reply = res.ok ? ((await res.json()) as { message: Reply }).message : null;
          if (reply?.status === "done") return set(key, { phase: "done", request });
          if (reply && (reply.status === "requested" || reply.status === "leased")) return poll(key, request);
          set(key, { phase: "failed", note: st.logsFailed });
        } catch (e) {
          reportCaught(e, "settings");
          set(key, { phase: "failed", note: st.logsFailed });
        }
      }, POLL_MS);
    },
    [api],
  );
  const start = useCallback(
    async (row: Target, hours: number) => {
      if (!api || !row.id) return;
      const key = logsKey(row);
      window.clearTimeout(timers.current[key]);
      set(key, { phase: "waiting" });
      try {
        const reply = await postMethod<Reply>(`${api}start`, { device: row.id, connection: row.connection ?? "", hours });
        if (!reply.request) return set(key, { phase: "failed", note: noteOf(reply) });
        if (reply.status === "done") return set(key, { phase: "done", request: reply.request });
        poll(key, reply.request);
      } catch (e) {
        reportCaught(e, "settings");
        set(key, { phase: "failed", note: shownError(e) });
      }
    },
    [api, poll],
  );
  const download = (request: string) => `/api/method/${api}download?${new URLSearchParams({ request })}`;
  return { enabled: !!api, states, start, download };
}

/** 「···」菜单里的「取日志 ›」子菜单。 */
export function LogsMenu({ onPick }: { onPick: (hours: number) => void }) {
  return (
    <SubMenu label={st.getLogs}>
      {LOG_HOURS.map((hours) => (
        <DropdownMenu.Item key={hours} className="cc-menu-item" onSelect={() => onPick(hours)}>
          {st.lastHours(hours)}
        </DropdownMenu.Item>
      ))}
    </SubMenu>
  );
}

/** 行内的那一句：取中「正在取日志…」、取好「下载日志」、没取到说原因。 */
export function LogsLine({ state, href }: { state?: LogState; href: (request: string) => string }) {
  if (!state) return null;
  if (state.phase === "done" && state.request) {
    return (
      <Button asChild variant="secondary" className="mt-(--cc-space-4) self-start">
        <a href={href(state.request)}>{st.logsDownload}</a>
      </Button>
    );
  }
  return (
    <div role={state.phase === "failed" ? "alert" : "status"} className="text-muted-foreground text-caption">
      {state.phase === "waiting" ? st.logsWaiting : state.note}
    </div>
  );
}
