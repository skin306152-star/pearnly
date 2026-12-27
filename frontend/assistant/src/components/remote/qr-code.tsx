// 二维码：黑白两色固定（深色界面里也是白底黑码，不然手机读不出），外观在 globals.css 的 .cc-remote-qr。
import { useMemo } from "react";
import { encode } from "uqr";

export function QrCode({ text, label }: { text: string; label: string }) {
  const { size, path } = useMemo(() => {
    const made = encode(text, { ecc: "M", border: 2 });
    const cells = made.data.flatMap((row, y) => row.flatMap((on, x) => (on ? [`M${x} ${y}h1v1h-1z`] : [])));
    return { size: made.size, path: cells.join("") };
  }, [text]);
  return (
    <svg className="cc-remote-qr" viewBox={`0 0 ${size} ${size}`} role="img" aria-label={label} shapeRendering="crispEdges">
      <path d={path} />
    </svg>
  );
}
