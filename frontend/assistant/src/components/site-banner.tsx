// 对话页欢迎处：这台电脑连着别的站点（同一种通道只连一家，`lib/desktop.ts` 的 otherSite）时明显写出来，并给「改连 本站」。
// 12-14 线上：员工登录正式站点，电脑还连着测试留下的站点，只在设置 → 连接 深处有按钮。点了以后的每种结局同设置页那一行（LinkAction）。
import { useEffect, useState } from "react";
import { LinkAction } from "@/components/settings";
import { Button } from "@/components/ui/button";
import { connectComputer, currentLink, type Link, onLink, useOtherSite } from "@/lib/desktop";
import { useProfile } from "@/lib/profile";
import { st } from "../i18n";

function useLink(): Link {
  const [value, setValue] = useState<Link>(currentLink());
  useEffect(() => onLink(setValue), []);
  return value;
}

export function SiteBanner() {
  const { api, site } = useOtherSite(useProfile()?.product);
  const link = useLink();
  if (!api || !site) return null;
  const connect = (options?: { replace?: number; rejoin?: boolean }) => void connectComputer(api, { ...options, switchSite: true });
  return (
    <div className="cc-install cc-enter flex-wrap justify-center">
      <span className="text-body">{st.connectedTo(site)}</span>
      {link.kind === "idle" || link.kind === "other_site" ? (
        <Button type="button" onClick={() => connect()}>
          {st.switchTo(location.host)}
        </Button>
      ) : (
        <LinkAction link={link} onConnect={connect} onDownload={() => void api.call("download_update")} disabled={false} />
      )}
    </div>
  );
}
