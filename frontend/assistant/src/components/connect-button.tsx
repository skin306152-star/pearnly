// 「连接」入口（12-05：没有账套这类写不了的，原来卡上只有灰按钮、没有去处）：打开设置里的「连接」（同选公司弹窗一家都没有时那枚，
// company-picker.tsx）；没有这一栏的地方不出。引导运行的卡（guide-operator / guide-review）、打字开的引导卡（guide-card）、右栏
// 「没有账套」那一行（session-panel LedgerMenu）同一枚。
//
// ConnectReasons：写不了、要人去连接账套的单按原因一行一个（服务端 guide.documents.connect_reasons：{reason, text, docs, act}，
// text 已按本页语言翻好），行尾张数与「连接」，同复核卡留下的那几行（guide-review 的 cc-guide-held）。

import type { FC } from "react";
import { Button } from "@/components/ui/button";
import { st } from "@/i18n";
import { openSettings, useHasConnections } from "@/lib/desktop";
import type { DocReason } from "@/lib/guide-run";

export const ConnectButton: FC<{ busy?: boolean }> = ({ busy }) => {
  const has = useHasConnections();
  if (!has) return null;
  return (
    <Button type="button" variant="secondary" size="xs" data-slot="cc-guide-connect" disabled={busy} onClick={() => openSettings("connections")}>
      {st.connect}
    </Button>
  );
};

export const ConnectReasons: FC<{ reasons?: readonly DocReason[]; busy?: boolean }> = ({ reasons, busy }) =>
  reasons?.length ? (
    <>
      {reasons.map((group) => (
        <div key={`${group.reason}:${group.text}`} className="cc-op-line" data-slot="cc-guide-held" data-reason={group.reason} data-act="connect">
          <span className="min-w-0 flex-1">{group.text}</span>
          <span className="tabular-nums">{group.docs.length}</span>
          <ConnectButton busy={busy} />
        </div>
      ))}
    </>
  ) : null;
