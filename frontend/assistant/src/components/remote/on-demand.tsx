// 用到才下载的那几包（远程画面、终端）：没下好时转圈，没下成说原因、给「重试」。不用 React 的 lazy：它没下成会抛到整页的错误边界，
// 整个 CC 都被换掉，而且记住失败、不能再试。
import { type ComponentType, type ReactNode, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Spinner } from "@/components/ui/spinner";
import { rc, t } from "@/i18n";
import { reportCaught } from "@/lib/caught";

type Module<P> = { default: ComponentType<P> };

export function OnDemand<P>({ load, frame, onClose, children }: {
  load: () => Promise<Module<P>>;
  /** 没下好时放在什么框里。 */
  frame: (waiting: ReactNode) => ReactNode;
  onClose: () => void;
  children: (Loaded: ComponentType<P>) => ReactNode;
}) {
  const [found, setFound] = useState<Module<P> | null>(null);
  const [failures, setFailures] = useState(0);
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    let alive = true;
    load().then((made) => alive && setFound(made), (error: unknown) => {
      reportCaught(error, "remote");
      if (alive) setFailures((n) => n + 1);
    });
    return () => {
      alive = false;
    };
  }, [load, turn]);
  if (found) return children(found.default);
  const failed = failures > turn;
  return frame(
    <Empty className="cc-remote-wait" role="status">
      {!failed && <Spinner />}
      <EmptyHeader><EmptyTitle>{failed ? rc.reason.network : rc.connecting}</EmptyTitle></EmptyHeader>
      <EmptyContent className="flex-row justify-center">
        <Button variant="outline" onClick={onClose}>{t("close")}</Button>
        {/* 再试还不行，多半是站点更新过、这一页是旧的：重新加载整页 */}
        {failed && <Button onClick={() => (turn ? location.reload() : setTurn(1))}>{turn ? t("reload") : t("retry")}</Button>}
      </EmptyContent>
    </Empty>,
  );
}
